# -*- coding: utf-8 -*-
"""商店购买流程：分段行为与停机语义。

这里不跑 OCR、不碰真图——`shop.scan` 与取帧按脚本给结果，验的是「先看什么、什么
时候收手、什么时候必须报失败」。
"""
from __future__ import annotations

from unittest.mock import MagicMock

import numpy as np
import pytest

from maaracing_master.core.nav_graph import ProbeOutcome
from maaracing_master.plugins.motorcade import shop, shop_flow


class _Lifecycle:
    def __init__(self) -> None:
        self.running = True

    def request_stop(self) -> None:
        self.running = False


class _Ctx:
    def __init__(self) -> None:
        self.lifecycle = _Lifecycle()
        self.capture = MagicMock()
        self.capture.frame_with_age = MagicMock(
            return_value=(np.zeros((32, 32, 3), dtype=np.uint8), 1, 0, 0.0))


class _Graph:
    def __init__(self, *, hits=(), unready=(), run_ok=True, on_click=None) -> None:
        self.hits = set(hits)
        self.unready = set(unready)
        self.run_ok = run_ok
        self.on_click = on_click
        self.runs: list[str] = []
        self.clicks: list[tuple] = []

    def run(self, entry, reached=None, *, deadline_s=None, save=None, terminals=None,
            stall_s=None) -> bool:
        self.runs.append(entry)
        return self.run_ok

    def probe(self, node, *, budget_s=None):
        if node in self.unready:
            return ProbeOutcome.NOT_READY
        return ProbeOutcome.HIT if node in self.hits else ProbeOutcome.MISS

    def click(self, cx, cy, box_norm, timeout_s) -> bool:
        self.clicks.append((cx, cy, box_norm))
        if self.on_click is not None:
            self.on_click()
        return True


class _RewardOnceGraph(_Graph):
    """奖励弹窗：首次命中确认购买，之后的关闭查询给有效未命中。"""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._reward_hits = 0

    def probe(self, node, *, budget_s=None):
        if node == shop_flow.NODE_REWARD:
            self._reward_hits += 1
            return ProbeOutcome.HIT if self._reward_hits == 1 else ProbeOutcome.MISS
        return super().probe(node)


def _item(**over) -> shop.ShopItem:
    base = dict(
        cell=shop.Cell(0, 0, (0.2, 0.1, 0.4, 0.3)),
        name="史诗零件-车架", quality="epic", price=2000,
        bought=0, limit=7, has_limit_row=True,
    )
    base.update(over)
    return shop.ShopItem(**base)


def _selection(candidates=(), *, uncertain=0, cells=10, limit_rows=9, remaining=7,
               named=None):
    """构造一帧扫卡结果。

    `named` 缺省与格数相同：真实帧里切出格子就有品名，`named=0` 只在「整页没读到字」
    时出现（`Selection.verdict` 靠它分流）。
    """
    return shop.Selection(candidates=list(candidates), skipped={}, cells=cells,
                          named=cells if named is None else named,
                          limit_rows=limit_rows, uncertain=uncertain,
                          remaining_total=remaining)


@pytest.fixture
def env(monkeypatch):
    """把扫卡与退大厅都换成桩，只留流程逻辑本身。"""
    scans: list[shop.Selection] = []
    leaves: list[int] = []

    monkeypatch.setattr(shop_flow, "get_det_engine",
                        lambda: MagicMock(recognize_blocks_in=lambda *a, **k: []))
    monkeypatch.setattr(shop_flow.shop, "scan", lambda *a, **k: scans.pop(0))
    monkeypatch.setattr(shop_flow, "return_to_hall", lambda graph, anchor: leaves.append(1) or True)
    monkeypatch.setattr(shop_flow.ShopBuyer, "_read_dialog",
                        lambda self: {"name": "", "consume": 2000, "limit": (0, 7)})
    # 等待窗口压到毫秒级：sleep 被换成空实现时，真实墙钟会拖慢用例
    monkeypatch.setattr(shop_flow, "DIALOG_WAIT_S", 0.01)
    monkeypatch.setattr(shop_flow, "OUTCOME_WAIT_S", 0.01)
    monkeypatch.setattr(shop_flow, "RECONCILE_WAIT_S", 0.0)
    monkeypatch.setattr(shop_flow, "ENTRY_HALL_S", 0.01)
    monkeypatch.setattr(shop_flow, "MAP_PROBE_S", 0.01)
    return scans, leaves


_ENTERED = {shop_flow.NODE_CONFIRM_MAP, shop_flow.NODE_MARKET_DETAIL,
            shop_flow.NODE_SHOP_READY}


def _buyer(graph, ctx, sleeps=None, cfg=None):
    return shop_flow.ShopBuyer(
        graph=graph, ctx=ctx, params=shop.load_scan_params(),
        cfg=cfg or shop_flow.ShopFlowConfig(), log=MagicMock(),
        ocr=MagicMock(), sleep=(sleeps.append if sleeps is not None else (lambda _s: None)),
    )


def test_entry_failure_gives_up_without_buying(env):
    scans, leaves = env
    graph = _Graph(run_ok=False)
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is False
    assert buyer.last_outcome == "enter_failed"
    assert graph.clicks == []
    assert leaves == []


def test_enter_skips_hall_when_already_in_map(env):
    """收菜停在地图交棒时，进店不再从大厅重新进图。"""
    scans, _ = env
    scans.append(_selection())
    graph = _Graph(hits=_ENTERED | {shop_flow.NODE_MARKET})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert shop_flow.NODE_OPEN_HALL not in graph.runs


def test_empty_shelf_finishes_and_returns_to_hall(env):
    scans, leaves = env
    scans.append(_selection(remaining=0))
    graph = _Graph(hits=_ENTERED)
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.last_outcome == "completed"
    assert buyer.range_confirmed is True
    assert buyer.last_leave_ok is True
    assert leaves == [1]
    assert shop_flow.NODE_BUY not in graph.runs


def test_clean_single_frame_finishes_without_extra_evidence(env):
    """单帧读数干净就收 `completed`：货架一屏即全表，不需要末端/覆盖证据。

    这条锁的是本次口径变更——模块不滚动、不做多帧，若还要求「列表末端信号」，
    每一帧都会掉进未完成分支，收尾永远是 warning。
    """
    scans, _ = env
    scans.append(_selection(remaining=0))
    graph = _Graph(hits=_ENTERED)
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.last_outcome == "completed"
    assert buyer.range_confirmed is True


def test_uncertain_page_is_resent_once_then_given_up(env):
    scans, _ = env
    scans.extend([_selection(uncertain=2), _selection(uncertain=2)])
    graph = _Graph(hits=_ENTERED)
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert scans == []
    assert buyer.purchased == 0
    assert buyer.last_outcome == "range_unconfirmed"
    assert buyer.range_confirmed is False


def test_successful_purchase_claims_reward_and_reconciles(env):
    scans, leaves = env
    scans.extend([
        _selection([_item()], remaining=7),
        _selection(remaining=0),      # 买后对账：总量下降
        _selection(remaining=0),      # 下一轮：没有可买
    ])
    graph = _RewardOnceGraph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.purchased == 1
    assert buyer.last_outcome == "completed"
    assert buyer.range_confirmed is True
    assert graph.clicks and graph.clicks[0][:2] == pytest.approx((0.3, 0.2))
    assert shop_flow.NODE_MAX in graph.runs and shop_flow.NODE_BUY in graph.runs
    assert leaves == [1]


def test_purchase_limit_rescan_confirms_no_stock(env):
    """到笔数上限后补一次收尾扫描：范围内确实无待处理项 → 正常完成。"""
    scans, _ = env
    scans.extend([
        _selection([_item()], remaining=7),
        _selection(remaining=0),      # 买后对账
        _selection(remaining=0),      # 到限后的收尾确认
    ])
    graph = _RewardOnceGraph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG})
    buyer = _buyer(graph, _Ctx(), cfg=shop_flow.ShopFlowConfig(max_purchases=1))
    assert buyer.run() is True
    assert buyer.purchased == 1
    assert buyer.last_outcome == "completed"
    assert buyer.range_confirmed is True


def test_purchase_limit_with_remaining_items_stays_incomplete(env):
    scans, _ = env
    scans.extend([
        _selection([_item()], remaining=7),
        _selection(remaining=7),      # 对账：总量没降
        _selection([_item()], remaining=7),   # 收尾仍可买
    ])
    graph = _RewardOnceGraph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG})
    buyer = _buyer(graph, _Ctx(), cfg=shop_flow.ShopFlowConfig(max_purchases=1))
    assert buyer.run() is True
    assert buyer.last_outcome == "purchase_limit"
    assert buyer.range_confirmed is False


def test_purchase_limit_with_uncertain_items_is_range_unconfirmed(env):
    scans, _ = env
    scans.extend([
        _selection([_item()], remaining=7),
        _selection(remaining=7),
        _selection(uncertain=1, remaining=7),   # 收尾有读不明白的卡
    ])
    graph = _RewardOnceGraph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG})
    buyer = _buyer(graph, _Ctx(), cfg=shop_flow.ShopFlowConfig(max_purchases=1))
    assert buyer.run() is True
    assert buyer.last_outcome == "range_unconfirmed"
    assert buyer.range_confirmed is False


def test_deadline_rescan_confirms_no_stock(env, monkeypatch):
    """总时限先到同样补收尾扫描；范围内无货时按完成收口。"""
    scans, _ = env
    scans.append(_selection(remaining=0))
    monkeypatch.setattr(shop_flow, "SHOP_DEADLINE_S", 0.0)
    buyer = _buyer(_Graph(hits=_ENTERED), _Ctx())
    assert buyer.run() is True
    assert buyer.last_outcome == "completed"
    assert buyer.range_confirmed is True


def test_deadline_with_remaining_items_stays_incomplete(env, monkeypatch):
    scans, _ = env
    scans.append(_selection([_item()], remaining=7))
    monkeypatch.setattr(shop_flow, "SHOP_DEADLINE_S", 0.0)
    buyer = _buyer(_Graph(hits=_ENTERED), _Ctx())
    assert buyer.run() is True
    assert buyer.last_outcome == "deadline"
    assert buyer.range_confirmed is False


def test_insufficient_money_closes_dialog_and_keeps_trying(env):
    scans, _ = env
    scans.extend([
        _selection([_item()], remaining=7),
        _selection(remaining=7),     # 下一轮仍在，但脚本里已无可买
    ])
    graph = _Graph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG, shop_flow.NODE_NO_MONEY})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.purchased == 0
    assert shop_flow.NODE_CLOSE in graph.runs


def test_shop_logs_are_details_until_module_reports_outcome(env):
    """进店与扫卡均保留原始诊断，由模块在退场后汇报最终结果。"""
    scans, _ = env
    scans.extend([_selection(remaining=7)])
    graph = _Graph(hits=_ENTERED)
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    calls = buyer.raw_log.call_args_list
    assert any(c.args[:2] == ("已进入经营商店", "INFO")
               for c in calls)
    assert all(c.kwargs == {"layer": "detail"} for c in calls)


def test_unclear_outcome_stops_buying(env):
    scans, _ = env
    scans.extend([_selection([_item()], remaining=7), _selection(remaining=7)])
    graph = _Graph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.purchased == 0
    assert shop_flow.NODE_CLOSE in graph.runs


def test_user_stop_during_purchase_returns_false(env):
    scans, leaves = env
    scans.append(_selection([_item()], remaining=7))
    ctx = _Ctx()
    graph = _Graph(hits=_ENTERED,
                   on_click=ctx.lifecycle.request_stop)
    # 点卡时用户叫停：不出现购买弹窗，流程应立刻收手
    graph.hits.add(shop_flow.NODE_BUY_DIALOG)
    buyer = _buyer(graph, ctx)
    assert buyer.run() is False
    assert buyer.last_outcome == "stopped"
    assert leaves == []


def test_engine_unavailable_is_warning_not_error(env, monkeypatch):
    """检测引擎不可用属于可跳过的降级：WARNING，且不得让业务卡失败。"""
    monkeypatch.setattr(
        shop_flow, "get_det_engine",
        lambda: MagicMock(recognize_blocks_in=lambda *a, **k: None))
    graph = _Graph(hits=_ENTERED)
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.last_outcome == "shelf_unreadable"
    buyer.raw_log.assert_any_call(
        "文字检测引擎不可用，跳过商店", "WARNING",
        layer="detail")
    assert not [c for c in buyer.raw_log.call_args_list
                if len(c.args) > 1 and c.args[1] == "ERROR"]


def test_leave_unconfirmed_is_recorded(env, monkeypatch):
    scans, _ = env
    scans.append(_selection(remaining=0))
    monkeypatch.setattr(shop_flow, "return_to_hall", lambda graph, anchor: False)
    buyer = _buyer(_Graph(hits=_ENTERED), _Ctx())
    assert buyer.run() is True
    assert buyer.last_outcome == "completed"
    assert buyer.last_leave_ok is False


def test_reconcile_reports_unverified_when_scans_are_not_comparable(env):
    scans, _ = env
    scans.extend([
        _selection([_item()], remaining=7),
        _selection(uncertain=1, remaining=7, cells=9),   # 格数变了 → 不可比
        _selection(remaining=7),
    ])
    graph = _RewardOnceGraph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    buyer.raw_log.assert_any_call(
        "购买结果未核实（两次扫卡的读数覆盖不可比），继续", "WARNING",
        layer="detail")


def test_reconcile_treats_fewer_limit_rows_as_comparable(env):
    """买掉一张后限购行会自然减少（真机实测 8→7），不能因此判不可比。

    回归锁：可比性原先连限购行数一起比，导致每次购买后都白等一轮再报未核实。
    """
    scans, _ = env
    scans.extend([
        _selection([_item()], remaining=7, limit_rows=8),
        _selection(remaining=5, limit_rows=7),   # 格数没变、限购行少一条 → 可比
        _selection(remaining=5, limit_rows=7),
    ])
    graph = _RewardOnceGraph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert not any("未核实" in str(c.args) for c in buyer.raw_log.call_args_list)


# ---------- 查询未取得结果：不得驱动退路或重复扣款 ----------


def test_entry_query_unknown_does_not_fall_back_to_hall(env):
    """交易中心查询未取得结果 → 不回退大厅入口，直接放弃本段。"""
    scans, leaves = env
    graph = _Graph(unready={shop_flow.NODE_MARKET})
    assert _buyer(graph, _Ctx()).run() is False
    assert shop_flow.NODE_OPEN_HALL not in graph.runs
    assert leaves == []


def test_entry_stale_miss_then_unknown_does_not_fall_back_to_hall(env, monkeypatch):
    """先见 MISS、随后一直查不成：最后一拍是未知，不能按入口退路重进。"""
    scans, leaves = env
    monkeypatch.setattr(shop_flow, "MAP_PROBE_S", 0.05)
    monkeypatch.setattr(shop_flow, "POLL_S", 0.01)

    class _StaleMissGraph(_Graph):
        def probe(self, node, *, budget_s=None):
            if node == shop_flow.NODE_MARKET:
                self.market_probes = getattr(self, "market_probes", 0) + 1
                if self.market_probes == 1:
                    return ProbeOutcome.MISS
                return ProbeOutcome.NOT_READY
            return super().probe(node)

    graph = _StaleMissGraph()
    assert _buyer(graph, _Ctx()).run() is False
    assert shop_flow.NODE_OPEN_HALL not in graph.runs
    assert leaves == []


def test_dialog_query_unknown_keeps_outcome_unconfirmed(env):
    """点卡后弹窗查询未知 → 不重发购买，也不把未知报成「弹窗没出现」。"""
    scans, _ = env
    scans.extend([_selection([_item()], remaining=7), _selection(remaining=7)])
    graph = _Graph(hits=_ENTERED, unready={shop_flow.NODE_BUY_DIALOG})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.purchased == 0
    buyer.raw_log.assert_any_call(
        "点卡后购买弹窗查询未取得结果：史诗零件-车架", "WARNING",
        layer="detail")
    assert shop_flow.NODE_BUY not in graph.runs
    assert shop_flow.NODE_CLOSE in graph.runs


def test_outcome_query_unknown_is_not_reported_as_no_feedback(env):
    """购买后奖励/不足查询未知 → 按「结果未取得」收口，不宣布既无奖励也无不足。"""
    scans, _ = env
    scans.extend([_selection([_item()], remaining=7), _selection(remaining=7)])
    graph = _Graph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG},
                   unready={shop_flow.NODE_REWARD, shop_flow.NODE_NO_MONEY})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.purchased == 0
    buyer.raw_log.assert_any_call(
        "购买结果未取得（奖励/不足查询未完成），按未核实处理", "WARNING",
        layer="detail")
    assert not any("既没奖励也没不足提示" in str(c.args)
                   for c in buyer.raw_log.call_args_list)


def test_claim_reward_unknown_is_not_treated_as_closed(env, monkeypatch):
    """奖励弹窗关闭未知：购买事实保留，但不能接着派下一笔购买。"""
    monkeypatch.setattr(shop_flow, "NODE_SHORT_S", 0.01)
    scans, _ = env
    scans.append(_selection([_item(name="第一张"), _item(name="第二张")], remaining=7))

    class _RewardUnknownGraph(_Graph):
        def probe(self, node, *, budget_s=None):
            if node == shop_flow.NODE_REWARD:
                self.reward_probes = getattr(self, "reward_probes", 0) + 1
                if self.reward_probes == 1:
                    return ProbeOutcome.HIT      # 购买结果先命中奖励
                return ProbeOutcome.NOT_READY    # 关闭确认时查询未知
            return super().probe(node)

    graph = _RewardUnknownGraph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.purchased == 1
    buyer.raw_log.assert_any_call(
        "奖励弹窗关闭未确认（查询未取得结果）", "WARNING",
        layer="detail")
    buyer.raw_log.assert_any_call(
        "奖励弹窗未确认关闭，停止本轮后续购买", "WARNING",
        layer="detail")
    assert graph.runs.count(shop_flow.NODE_BUY) == 1, "界面未确认恢复时不得再派下一笔购买"


def test_probe_budget_exhausted_returns_zero(monkeypatch):
    """回执窗口耗尽后预算为 0：调用方不得再开新查询，更不能拿迟到结果判余额不足。"""
    clock = {"t": 100.0}
    monkeypatch.setattr(shop_flow.time, "monotonic", lambda: clock["t"])
    assert shop_flow._probe_budget(100.0) == 0.0
    assert shop_flow._probe_budget(99.0) == 0.0
    assert shop_flow._probe_budget(100.1) > 0.0


def test_dialog_sold_out_skips_card_and_completes(env, monkeypatch):
    """货架把已售罄的卡残读成候选：弹窗读到已买满就跳过，不再重试也不拖垮整轮。"""
    scans, _ = env
    scans.extend([_selection([_item()], remaining=7),
                  _selection([_item()], remaining=7)])
    monkeypatch.setattr(shop_flow.ShopBuyer, "_read_dialog",
                        lambda self: {"name": "", "consume": 2000, "limit": (7, 7)})
    graph = _Graph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.purchased == 0
    assert buyer.last_outcome == "completed"
    assert buyer.range_confirmed is True
    assert shop_flow.NODE_BUY not in graph.runs
    assert len(graph.clicks) == 1, "确认售罄后不得再点同一张卡"
    buyer.raw_log.assert_any_call(
        "弹窗显示已售罄：史诗零件-车架（7/7），跳过这张卡", "WARNING",
        layer="detail")


def test_dialog_sold_out_skips_only_that_card(env, monkeypatch):
    """确认售罄只跳过那一格：同一 frame 里其余候选照常买。"""
    scans, _ = env
    first = _item(cell=shop.Cell(0, 0, (0.2, 0.1, 0.4, 0.3)))
    second = _item(cell=shop.Cell(0, 1, (0.4, 0.1, 0.6, 0.3)),
                   name="高级零件-车架", quality="high")
    scans.extend([
        _selection([first, second], remaining=7),
        _selection([first, second], remaining=7),
        _selection(remaining=0),   # 买后对账
        _selection(remaining=0),   # 下一轮扫卡
    ])
    limits = [(7, 7), (0, 7)]
    monkeypatch.setattr(shop_flow.ShopBuyer, "_read_dialog",
                        lambda self: {"name": "", "consume": 2000,
                                      "limit": limits.pop(0)})
    graph = _RewardOnceGraph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG,
                                              shop_flow.NODE_REWARD})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.purchased == 1
    assert buyer.last_outcome == "completed"
    assert len(graph.clicks) == 2
    assert graph.runs.count(shop_flow.NODE_BUY) == 1


def test_dialog_sold_out_identity_survives_reflow(env, monkeypatch):
    """买掉别的卡后整排会前移：售罄卡按品名+价格记，换位后仍只跳过它自己。"""
    scans, _ = env
    dead = _item(cell=shop.Cell(0, 0, (0.2, 0.1, 0.4, 0.3)))             # 2000
    other = _item(cell=shop.Cell(0, 1, (0.4, 0.1, 0.6, 0.3)),
                  name="高级零件-车架", quality="high", price=400)
    scans.extend([
        _selection([dead, other], remaining=7),   # 售罄卡在左
        _selection([other, dead], remaining=7),   # 换位后售罄卡移到右
        _selection(remaining=0),                  # 买后对账
        _selection(remaining=0),                  # 下一轮扫卡
    ])
    limits = [(7, 7), (0, 7)]
    monkeypatch.setattr(shop_flow.ShopBuyer, "_read_dialog",
                        lambda self: {"name": "", "consume": 2000,
                                      "limit": limits.pop(0)})
    graph = _RewardOnceGraph(hits=_ENTERED | {shop_flow.NODE_BUY_DIALOG,
                                              shop_flow.NODE_REWARD})
    buyer = _buyer(graph, _Ctx())
    assert buyer.run() is True
    assert buyer.purchased == 1
    assert len(graph.clicks) == 2
    buyer.raw_log.assert_any_call(
        "已购买 高级零件-车架，消耗 2000", "INFO", layer="detail")
    assert not any("已购买 史诗零件-车架" in str(c.args)
                   for c in buyer.raw_log.call_args_list)


def test_read_dialog_reads_limit_roi_from_calibration():
    """弹窗口径必须与读取面一致：缺一块在第一次购买就抛，而不是扫卡中途。"""

    class _NullOcr:
        def recognize(self, frame, roi):
            return None

    buyer = shop_flow.ShopBuyer(
        graph=_Graph(), ctx=_Ctx(), params=shop.load_scan_params(),
        cfg=shop_flow.ShopFlowConfig(), log=MagicMock(),
        ocr=_NullOcr(), sleep=lambda _s: None,
    )
    assert buyer._read_dialog() == {"name": "", "consume": None, "limit": None}
