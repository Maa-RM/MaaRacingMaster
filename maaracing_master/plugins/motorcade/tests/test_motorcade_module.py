# -*- coding: utf-8 -*-
"""车队经营模块宿主：装配契约与结局映射。

模块本体无状态机——这里看护的是「装配哪些真源、run 的入口/终点/时限、三种
结局怎么落到返回值、停止与清理怎么接线」。NavGraph 用桩替换，不碰框架。
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from maaracing_master.core.logger import Logger
from maaracing_master.plugins.motorcade import module as m


class _FakeLifecycle:
    def __init__(self) -> None:
        self.running = True
        self.stop_requested = False

    def request_stop(self) -> None:
        self.stop_requested = True
        self.running = False


class _FakeCtx:
    def __init__(self, connect_ok=True, aspect_ok=True) -> None:
        self.connect = MagicMock(return_value=connect_ok)
        self.check_window_aspect = MagicMock(return_value=aspect_ok)
        self.lifecycle = _FakeLifecycle()


class _FakeGraph:
    """NavGraph 桩：记录装配与跑图参数，结局可配。"""

    last_outcome = "reached"

    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.plugins = []
        self.load_called = False
        self.run_args = None
        self.run_result = True
        self.outcome = "reached"
        self.stop_called = False
        self.shutdown_called = False
        self.log_group = "unset"

    def add_plugin(self, pipeline_dir, image_dir) -> None:
        self.plugins.append((str(pipeline_dir), str(image_dir)))

    def set_log_group(self, group_id) -> None:
        self.log_group = group_id

    def load(self) -> bool:
        self.load_called = True
        return True

    def run(self, entry, reached=None, *, deadline_s=None, save=None,
            terminals=None, stall_s=None) -> bool:
        self.run_args = (entry, reached, deadline_s)
        self.terminals = terminals
        self.last_outcome = self.outcome
        return self.run_result

    def probe(self, node):
        return "hit"    # 退路判大厅：桩一律当「已在大厅」，不点任何控件

    def request_stop(self) -> None:
        self.stop_called = True

    def shutdown(self) -> bool:
        self.shutdown_called = True
        return True


@pytest.fixture
def env(monkeypatch):
    ctx = _FakeCtx()
    graphs: list[_FakeGraph] = []

    def _make_graph(ctx):
        g = _FakeGraph(ctx)
        graphs.append(g)
        return g

    monkeypatch.setattr(m, "NavGraph", _make_graph)
    monkeypatch.setattr(m, "logger", MagicMock())
    return ctx, graphs


def test_pre_clean_runs_before_hall_normalize(env, monkeypatch):
    calls = []

    def fake_prepare(graph, **kw):
        calls.append(kw)
        return True

    monkeypatch.setattr(m, "prepare_hall", fake_prepare, raising=False)
    orig_run = _FakeGraph.run
    order = []

    def tracked_run(self, entry, *args, **kwargs):
        order.append(entry)
        return orig_run(self, entry, *args, **kwargs)

    monkeypatch.setattr(_FakeGraph, "run", tracked_run)
    mod = m.MotorcadeModule(env[0])
    assert mod.start() is True
    assert len(calls) == 1 and "startup.anchor.hall_race" in calls[0]["accept_anchors"]
    assert order[0] == "startup.hall.normalize"


def test_pre_clean_stop_aborts_before_normalize(env, monkeypatch):
    def stop_in_prepare(graph, **kw):
        graph.ctx.lifecycle.running = False
        return False

    monkeypatch.setattr(m, "prepare_hall", stop_in_prepare, raising=False)
    mod = m.MotorcadeModule(env[0])
    assert mod.start() is False
    assert graphs_empty_or_no_normalize(env[1])


def graphs_empty_or_no_normalize(graphs):
    return all(g.run_args is None or g.run_args[0] != "startup.hall.normalize"
               for g in graphs)


def test_pre_clean_timeout_still_runs_hall_normalize(env, monkeypatch):
    monkeypatch.setattr(m, "prepare_hall", lambda graph, **kw: False,
                        raising=False)
    entries = []
    orig_run = _FakeGraph.run

    def tracked_run(self, entry, *args, **kwargs):
        entries.append(entry)
        return orig_run(self, entry, *args, **kwargs)

    monkeypatch.setattr(_FakeGraph, "run", tracked_run)
    mod = m.MotorcadeModule(env[0])
    assert mod.start() is True
    assert "startup.hall.normalize" in entries


def test_start_reached_returns_true(env):
    ctx, graphs = env
    mod = m.MotorcadeModule(ctx)
    assert mod.start() is True
    g = graphs[0]
    assert g.run_args == ("motorcade.boot", "motorcade.__exit.经营地图", m.RUN_DEADLINE_S)
    assert mod.current_stage is None        # finally 收尾清阶段
    # 装配两份真源：插件图 + 启动链（大厅锚点引用源）
    assert len(g.plugins) == 2
    assert g.plugins[0][0].endswith("plugins\\motorcade\\resources\\pipeline") or \
        g.plugins[0][0].endswith("plugins/motorcade/resources/pipeline")
    assert "startup" in g.plugins[1][0]


def test_start_deadline_is_failure(env, monkeypatch):
    ctx, graphs = env
    mod = m.MotorcadeModule(ctx)

    def _make_fail(ctx):
        g = _FakeGraph(ctx)
        g.run_result = False
        g.outcome = "deadline"
        graphs.append(g)
        return g

    monkeypatch.setattr(m, "NavGraph", _make_fail)
    assert mod.start() is False


def test_start_stopped_is_failure(env, monkeypatch):
    ctx, graphs = env
    mod = m.MotorcadeModule(ctx)

    def _make_stop(ctx):
        g = _FakeGraph(ctx)
        g.run_result = False
        g.outcome = "stopped"
        graphs.append(g)
        return g

    monkeypatch.setattr(m, "NavGraph", _make_stop)
    assert mod.start() is False


def test_start_load_failure_returns_false(env, monkeypatch):
    ctx, graphs = env
    mod = m.MotorcadeModule(ctx)

    def _make_noload(ctx):
        g = _FakeGraph(ctx)
        g.load = lambda: False
        graphs.append(g)
        return g

    monkeypatch.setattr(m, "NavGraph", _make_noload)
    assert mod.start() is False


def test_start_connect_failure_returns_false(env):
    ctx, graphs = env
    ctx.connect = MagicMock(return_value=False)
    mod = m.MotorcadeModule(ctx)
    assert mod.start() is False
    assert graphs == []                       # 未起跑就终止：不建图


def test_start_aspect_failure_returns_false(env):
    ctx, graphs = env
    ctx.check_window_aspect = MagicMock(return_value=False)
    mod = m.MotorcadeModule(ctx)
    assert mod.start() is False
    assert graphs == []


def test_unknown_breakpoint_raises(env):
    """无阶段模块不接受任何断点起点（旧的单阶段名同样不再合法）。"""
    ctx, graphs = env
    mod = m.MotorcadeModule(ctx)
    assert m.MotorcadeModule.STAGE_ORDER == []
    with pytest.raises(ValueError):
        mod.start(start_from="经营收菜")


def test_zero_config_offers_no_summary_and_no_stage(env):
    """任务卡默认不挂摘要、不列阶段：商店开关默认关，流程仍是单 dwell 收敛图。

    摘要是「可选项的快速提示」：开关关着就没有可提示的内容；单 dwell 图没有可插入
    的线性起点，硬拆阶段只会得到一个假断点。
    """
    ctx, _ = env
    mod = m.MotorcadeModule(ctx)
    assert m.MotorcadeModule.DEFAULT_MODULE_CONFIG["auto_buy_parts"] is False
    assert m.MotorcadeModule.config_summary({}) == []
    assert mod.start() is True
    assert mod.current_stage is None


def test_summary_and_scope_follow_the_switch():
    assert m.MotorcadeModule.config_summary({"auto_buy_parts": True}) == ["配件购买：史诗+高级"]
    assert m.MotorcadeModule.config_summary(
        {"auto_buy_parts": True, "buy_scope": "all"}) == ["配件购买：全品质"]
    assert m.MotorcadeModule.config_summary(
        {"auto_buy_parts": True, "buy_scope": "bogus"}) == ["配件购买：史诗+高级"]
    assert m.MotorcadeModule.normalize_config(
        {"auto_buy_parts": 1, "buy_scope": "epic"}) == {"auto_buy_parts": True, "buy_scope": "epic"}


def test_partial_patch_does_not_reset_the_other_field():
    """GUI 每次只提交改动的那个键：归一化不能给缺失键造值。

    回归锁：曾无条件补默认值，导致点「购买范围」把「自动购买配件」关掉、
    点开关又把范围重置回默认。
    """
    assert m.MotorcadeModule.normalize_config({"buy_scope": "epic"}) == {"buy_scope": "epic"}
    assert m.MotorcadeModule.normalize_config({"auto_buy_parts": True}) == {
        "auto_buy_parts": True}
    # 提交了才校验：非法范围仍折回默认，缺键仍不出现
    assert m.MotorcadeModule.normalize_config({"buy_scope": "bogus"}) == {
        "buy_scope": "epic_high"}
    assert m.MotorcadeModule.normalize_config({"auto_buy_parts": 1}) == {
        "auto_buy_parts": True}
    assert m.MotorcadeModule.normalize_config({}) == {}


def test_config_roundtrip_and_unknown_keys_ignored(env):
    ctx, _ = env
    mod = m.MotorcadeModule(ctx)
    assert mod.get_module_config() == {"auto_buy_parts": False, "buy_scope": "epic_high"}
    out = mod.set_module_config({"auto_buy_parts": True, "buy_scope": "all"})
    assert out == {"auto_buy_parts": True, "buy_scope": "all"}
    assert mod.set_module_config("not-a-dict")["auto_buy_parts"] is True
    assert mod.set_module_config({"buy_scope": "nope"})["buy_scope"] == "epic_high"


def test_shop_phase_runs_only_after_collection_returns_to_hall(env, monkeypatch):
    """两段顺序：先收菜到大厅，再进店。开关关着时商店段一次都不碰。"""
    ctx, graphs = env
    calls: list[str] = []

    class _StubBuyer:
        last_outcome = "completed"
        range_confirmed = True
        last_leave_ok = True
        purchased = 0

        def __init__(self, **kwargs) -> None:
            calls.append("buyer")

        def run(self) -> bool:
            calls.append("run")
            return True

    monkeypatch.setattr(m.shop_flow, "ShopBuyer", _StubBuyer)
    monkeypatch.setattr(m, "load_scan_params", lambda: {}, raising=False)

    mod = m.MotorcadeModule(ctx)
    mod.set_module_config({"auto_buy_parts": False})
    assert mod.start() is True
    assert calls == []

    mod2 = m.MotorcadeModule(ctx)
    mod2.set_module_config({"auto_buy_parts": True})
    assert mod2.start() is True
    assert calls == ["buyer", "run"]
    assert graphs[-1].run_args[0] == "motorcade.boot"


def test_collection_stops_at_map_and_closes_to_hall_itself(env, monkeypatch):
    """关商店时收菜停在地图，退回大厅由模块完成（图的正常出口不再点返回）。"""
    ctx, graphs = env
    calls = []
    monkeypatch.setattr(m, "return_to_hall",
                        lambda graph, anchor: calls.append(anchor) or True)
    mod = m.MotorcadeModule(ctx)
    assert mod.start() is True
    assert calls == [m.shop_flow.HALL_ANCHOR]
    assert graphs[-1].run_args[1] == m._MAP_EXIT


def test_map_exit_miss_falls_back_to_hall_without_failing(env, monkeypatch):
    """地图出口没认到、图按老路退回大厅时，收菜按完成处理，不把整轮判失败。"""
    ctx, graphs = env
    original = _FakeGraph.run

    def _run(self, entry, reached=None, **kwargs):
        if kwargs.get("terminals"):
            self.run_args = (entry, reached, kwargs.get("deadline_s"))
            self.last_outcome = "hall_fallback"
            return False
        return original(self, entry, reached, **kwargs)

    monkeypatch.setattr(_FakeGraph, "run", _run)
    mod = m.MotorcadeModule(ctx)
    assert mod.start() is True


def test_collection_hands_over_at_map_without_closing_when_shop_on(env, monkeypatch):
    """开商店时模块不提前退回大厅——买完由商店段自己退。"""
    ctx, graphs = env
    calls = []
    monkeypatch.setattr(m, "return_to_hall",
                        lambda graph, anchor: calls.append(anchor) or True)
    monkeypatch.setattr(m, "load_scan_params", lambda: {}, raising=False)

    class _Buyer:
        last_outcome = "completed"
        range_confirmed = True
        last_leave_ok = True
        purchased = 0

        def __init__(self, **kwargs) -> None:
            pass

        def run(self) -> bool:
            return True

    monkeypatch.setattr(m.shop_flow, "ShopBuyer", _Buyer)
    mod = m.MotorcadeModule(ctx)
    mod.set_module_config({"auto_buy_parts": True})
    assert mod.start() is True
    assert calls == []
    assert graphs[-1].run_args[1] == m._MAP_EXIT


def test_shop_phase_does_not_mask_user_stop(env, monkeypatch):
    """商店段遇用户停止必须让 start 返回 False——不能当成「降级成功」。"""
    ctx, _ = env

    class _StopBuyer:
        def __init__(self, **kwargs) -> None:
            pass

        def run(self) -> bool:
            ctx.lifecycle.running = False
            return False

    monkeypatch.setattr(m.shop_flow, "ShopBuyer", _StopBuyer)
    monkeypatch.setattr(m, "load_scan_params", lambda: {}, raising=False)
    mod = m.MotorcadeModule(ctx)
    mod.set_module_config({"auto_buy_parts": True})
    assert mod.start() is False


def test_shop_phase_failure_keeps_collection_result(env, monkeypatch):
    """商店段自身故障只降级：收菜已经完成，不能让整轮变成失败。"""
    ctx, _ = env

    class _BrokenBuyer:
        def __init__(self, **kwargs) -> None:
            raise RuntimeError("弹窗没识别出来")

    monkeypatch.setattr(m.shop_flow, "ShopBuyer", _BrokenBuyer)
    monkeypatch.setattr(m, "load_scan_params", lambda: {}, raising=False)
    mod = m.MotorcadeModule(ctx)
    mod.set_module_config({"auto_buy_parts": True})
    assert mod.start() is True


def test_collection_exits_at_map_after_all_tasks():
    """收菜任务走完后必须就地交棒，不能还挂着「点返回」。

    回归锁（2026-12-04 真机两次）：下一节点只执行第一个命中的，完赛探针一旦命中
    就带走整个分支——它 next 里排着「点返回」时，新出口永远轮不到，收菜照样退回
    大厅。出口必须挂在完赛探针（赛事全绿、派遣无需再做）之后。
    """
    import json

    from maaracing_master.plugins.motorcade import RES_DIR

    graph = json.loads(
        (RES_DIR / "pipeline" / "motorcade.json").read_text(encoding="utf-8"))
    assert graph["motorcade.完赛探针"]["next"] == [
        "motorcade.金pin门", "motorcade.__exit.经营地图"]
    assert "motorcade.__exit.经营地图" not in graph["motorcade.地图门"]["next"]


def test_cover_points_to_a_file_in_its_own_resources():
    """封面归插件：声明相对 resources/ 的文件名，图随插件目录进发布包。"""
    from maaracing_master.plugins.motorcade import RES_DIR

    assert m.MotorcadeModule.COVER == "cover.jpg"
    assert (RES_DIR / m.MotorcadeModule.COVER).is_file()


def test_stop_requests_lifecycle_and_graph(env):
    ctx, graphs = env
    mod = m.MotorcadeModule(ctx)
    mod.start()
    g = graphs[0]
    mod.stop()
    assert ctx.lifecycle.stop_requested is True
    assert g.stop_called is True


def test_cleanup_shuts_graph_down(env):
    ctx, graphs = env
    mod = m.MotorcadeModule(ctx)
    mod.start()
    g = graphs[0]
    assert mod.cleanup() is True
    assert g.shutdown_called is True


def test_cleanup_without_start_is_true(env):
    ctx, _ = env
    mod = m.MotorcadeModule(ctx)
    assert mod.cleanup() is True


def test_offline_ctx_rejected(env):
    mod = m.MotorcadeModule(None)
    with pytest.raises(AssertionError):
        mod.start()


def test_replacement_panel_gate_is_reachable_only_after_sign_click():
    """替换面板的门只能由「点签约」进来，不能进起跑汇聚的轮询表。

    起跑汇聚会在任意画面轮询：若它也能命中替换面板，那么一个「来源不明」的面板
    （上一轮残留 / 人手点开）会被直接点掉第一张卡并确认签约——绕过了造访面板上的
    升级箭头判据，可能换走更强的现役车手。放进链里则只有点过签约才会走到这里。
    """
    import json

    from maaracing_master.plugins.motorcade import RES_DIR

    graph = json.loads((RES_DIR / "pipeline" / "motorcade.json").read_text(encoding="utf-8"))
    assert "motorcade.替换门" not in graph["motorcade.boot"]["next"]
    assert "motorcade.替换门" in graph["motorcade.点签约"]["next"]


def test_hall_showcase_wake_is_wired_into_boot():
    """展示态唤醒必须进车队汇聚表，且点完要回**本图**汇聚表。

    直接引用启动链那个唤醒节点会让跑图在「刚点掉动画、还没干活」时被判完成：
    它点完回启动链确认链，确认链的终点没有 next，任务一命中终点就结束，而收菜段
    的终点判据正是「到大厅」。
    """
    import json

    from maaracing_master.plugins.motorcade import RES_DIR

    graph = json.loads((RES_DIR / "pipeline" / "motorcade.json").read_text(encoding="utf-8"))
    nxt = graph["motorcade.boot"]["next"]
    assert "motorcade.大厅待机" in nxt
    assert "startup.hall.idle" not in nxt, "不能用启动链的唤醒节点：它的 next 通到终点"
    wake = graph["motorcade.大厅待机"]
    assert wake["recognition"]["type"] == "And"
    assert wake["recognition"]["param"]["all_of"] == [
        "startup.spec.race_btn", "startup.spec.showcase_cta"]
    assert wake["next"] == ["motorcade.boot"]


def test_back_and_home_are_two_entries():
    """返回（退一级）与回主页（终局出口）必须分开：合在一起时主页键会赢。

    真机实测造访面板上两键同框同分、主页排在前面，于是「刷完候选」那一步直接
    跳回大厅、整轮提前结束。返回只在面板内推进，回主页留在汇聚表末位当退路。
    """
    import json

    from maaracing_master.plugins.motorcade import RES_DIR

    graph = json.loads((RES_DIR / "pipeline" / "motorcade.json").read_text(encoding="utf-8"))
    back = graph["motorcade.点返回"]["recognition"]["param"]["any_of"]
    home = graph["motorcade.回大厅"]["recognition"]["param"]["any_of"]
    assert back == ["startup.spec.back"], "面板内推进不得带主页键"
    assert home == ["startup.spec.home"]
    assert graph["motorcade.boot"]["next"][-1] == "motorcade.回大厅", \
        "回主页必须是汇聚表的最后一位（退路）"


def test_reward_popup_clicks_bottom_continue_zone():
    """奖励弹窗按名引用启动链的「奖励」标题规格，但必须点底部继续区而非标题框。

    多行奖励弹窗展开时标题会从 y≈0.28 上移到 y≈0.08，点标题框中心会在点击前
    停顿后落入第一行卡片并点开详情卡；底部提示区位于全部卡片与下翻箭头之下。
    """
    import json

    from maaracing_master.plugins.motorcade import RES_DIR

    graph = json.loads((RES_DIR / "pipeline" / "motorcade.json").read_text(encoding="utf-8"))
    reward = graph["motorcade.奖励弹窗"]
    assert reward["recognition"]["type"] == "Or"
    assert reward["recognition"]["param"]["any_of"] == ["startup.spec.reward_title"]
    action = reward["action"]["param"]
    assert action["custom_action"] == "MaaRM_Input"
    x, y = action["custom_action_param"]["point"]
    assert 0.45 <= x <= 0.55 and 0.91 <= y <= 0.96, f"落点不在底部继续提示带: {x}, {y}"
    # 商店结算直接接纯规格，缩短追溯链（不再经清场节点转一层）
    shop_reward = graph["motorcade._shop.奖励"]
    assert shop_reward["recognition"]["param"]["any_of"] == ["startup.spec.reward_title"]
    # 驱赶弹窗仍按识别框中心点击文字按钮（正常路径回归）
    assert graph["motorcade.驱赶弹窗"]["action"]["param"]["custom_action"] == "MaaRM_Click"


# ---------- 业务卡：一次运行一张，终态显式提交 ----------


@pytest.fixture
def log_env(monkeypatch, tmp_path):
    """真实 Logger + 导航图桩：看业务卡的开合与终态。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(m, "logger", lg)
    ctx = _FakeCtx()
    graphs: list[_FakeGraph] = []

    def _make_graph(ctx):
        g = _FakeGraph(ctx)
        graphs.append(g)
        return g

    monkeypatch.setattr(m, "NavGraph", _make_graph)
    monkeypatch.setattr(m, "return_to_hall", lambda graph, anchor: True)
    return ctx, graphs, lg


def _records(lg):
    return [r for _s, r in lg._lines]


def _group_events(lg):
    return [r for r in _records(lg) if r["event_type"] in ("group_start", "group_end")]


def _log_records(lg, level=None):
    return [r for r in _records(lg)
            if r["event_type"] == "log" and (level is None or r["level"] == level)]


class _ShopBuyerStub:
    """商店段收口桩：结构化属性即模块判断终态的唯一依据。"""

    def __init__(self, *, outcome="completed", range_confirmed=True,
                 leave_ok=True, purchased=0, stop=False, run_ok=True) -> None:
        self.last_outcome = outcome
        self.range_confirmed = range_confirmed
        self.last_leave_ok = leave_ok
        self.purchased = purchased
        self._stop = stop
        self._run_ok = run_ok

    def run(self) -> bool:
        return self._run_ok


def _install_buyer(monkeypatch, ctx, **kwargs):
    stub = _ShopBuyerStub(**kwargs)

    def _make_buyer(**_kwargs):
        if stub._stop:
            ctx.lifecycle.running = False
        return stub

    monkeypatch.setattr(m.shop_flow, "ShopBuyer", _make_buyer)
    monkeypatch.setattr(m, "load_scan_params", lambda: {}, raising=False)
    return stub


def test_single_business_group_and_success(log_env):
    """正常收菜完成：整流程一个 group_start / 一个 group_end，终态 success。"""
    ctx, _graphs, lg = log_env
    mod = m.MotorcadeModule(ctx)
    assert mod.start() is True
    events = _group_events(lg)
    assert [e["event_type"] for e in events] == ["group_start", "group_end"]
    assert events[0]["title"] == "[车队经营]"
    assert events[0]["kind"] == "session"
    assert events[0]["fields"] == {"module_name": "车队经营"}
    assert events[-1]["outcome"] == "success"
    assert events[-1]["has_warning"] is False
    assert not _log_records(lg, "ERROR")
    gid = events[0]["group_id"]
    assert all(r["group_id"] == gid for r in _log_records(lg)), "正文必须都归同一张卡"


def test_report_layers_on_business_card(log_env):
    """开始是细则，关掉自动购买时只汇报收菜与退场结果且不重复卡头徽章与前缀。"""
    ctx, _graphs, lg = log_env
    mod = m.MotorcadeModule(ctx)
    assert mod.start() is True
    logs = _log_records(lg)
    assert logs[0]["fields"] == {"layer": "detail"}
    assert logs[0]["message"] == "仅收菜"
    assert all(not r["message"].startswith("[") for r in logs)
    reports = [row for row in logs if row["fields"]["layer"] == "report"]
    assert reports == [logs[-1]]
    assert reports[0]["fields"] == {"layer": "report"}
    assert "收菜完成，已回大厅" in reports[0]["message"]


def test_unexpected_return_to_hall_exception_closes_failed_group(log_env, monkeypatch):
    ctx, _graphs, lg = log_env

    def broken_return(*_args):
        raise RuntimeError("退场异常")

    monkeypatch.setattr(m, "return_to_hall", broken_return)
    with pytest.raises(RuntimeError, match="退场异常"):
        m.MotorcadeModule(ctx).start()

    events = _group_events(lg)
    assert [e["event_type"] for e in events] == ["group_start", "group_end"]
    assert events[-1]["outcome"] == "failure"
    assert all(r["fields"]["layer"] == "detail" for r in _log_records(lg))


def test_shop_success_stays_in_the_same_group(log_env, monkeypatch):
    """商店段不再另开组：成功购买也只落同一张业务卡。"""
    ctx, _graphs, lg = log_env
    _install_buyer(monkeypatch, ctx, outcome="completed",
                   range_confirmed=True, leave_ok=True, purchased=2)
    mod = m.MotorcadeModule(ctx)
    mod.set_module_config({"auto_buy_parts": True})
    assert mod.start() is True
    events = _group_events(lg)
    assert [e["event_type"] for e in events] == ["group_start", "group_end"]
    assert events[-1]["outcome"] == "success"
    reports = [r for r in _log_records(lg) if r["fields"]["layer"] == "report"]
    assert len(reports) == 1
    assert reports[0]["fields"] == {"layer": "report"}
    assert "已买 2 笔配件" in reports[0]["message"]
    assert reports[0]["seq"] < events[-1]["seq"]


def test_collection_stop_is_incomplete_without_error(log_env, monkeypatch):
    """主动停止：终态 incomplete，停止事实 INFO「已停止」，不得再记 ERROR。"""
    ctx, _graphs, lg = log_env

    class _StopGraph(_FakeGraph):
        def run(self, entry, reached=None, **kwargs):
            self.last_outcome = "stopped"
            ctx.lifecycle.running = False
            return False

    monkeypatch.setattr(m, "NavGraph", lambda _ctx: _StopGraph(_ctx))
    mod = m.MotorcadeModule(ctx)
    assert mod.start() is False
    end = [e for e in _group_events(lg) if e["event_type"] == "group_end"]
    assert len(end) == 1 and end[0]["outcome"] == "incomplete"
    assert not _log_records(lg, "ERROR")
    assert any("已停止" in r["message"] for r in _log_records(lg, "INFO"))


def test_shop_stop_is_incomplete_without_error(log_env, monkeypatch):
    ctx, _graphs, lg = log_env
    _install_buyer(monkeypatch, ctx, stop=True)
    mod = m.MotorcadeModule(ctx)
    mod.set_module_config({"auto_buy_parts": True})
    assert mod.start() is False
    end = [e for e in _group_events(lg) if e["event_type"] == "group_end"]
    assert len(end) == 1 and end[0]["outcome"] == "incomplete"
    assert not _log_records(lg, "ERROR")
    assert any("已停止" in r["message"] for r in _log_records(lg, "INFO"))


def test_collection_failure_is_failure_with_error(log_env, monkeypatch):
    ctx, _graphs, lg = log_env

    class _DeadlineGraph(_FakeGraph):
        def run(self, entry, reached=None, **kwargs):
            if entry == m.STARTUP_HALL_NORMALIZE:
                return True
            self.last_outcome = "deadline"
            return False

    monkeypatch.setattr(m, "NavGraph", lambda _ctx: _DeadlineGraph(_ctx))
    mod = m.MotorcadeModule(ctx)
    assert mod.start() is False
    end = [e for e in _group_events(lg) if e["event_type"] == "group_end"]
    assert len(end) == 1 and end[0]["outcome"] == "failure"
    assert any("收菜未完成（deadline）" in r["message"] for r in _log_records(lg, "ERROR"))


def test_graph_load_failure_is_reported_in_failed_group(log_env, monkeypatch):
    ctx, _graphs, lg = log_env
    monkeypatch.setattr(_FakeGraph, "load", lambda _self: False)

    assert m.MotorcadeModule(ctx).start() is False

    start, end = _group_events(lg)
    error, = _log_records(lg, "ERROR")
    assert start["group_id"] == error["group_id"] == end["group_id"]
    assert end["outcome"] == "failure"
    assert error["fields"]["layer"] == "report"


def test_shop_range_unconfirmed_is_warning(log_env, monkeypatch):
    """范围未确认：整卡 warning，正文给原因与已确认笔数。"""
    ctx, _graphs, lg = log_env
    _install_buyer(monkeypatch, ctx, outcome="range_unconfirmed",
                   range_confirmed=False, leave_ok=True, purchased=2)
    mod = m.MotorcadeModule(ctx)
    mod.set_module_config({"auto_buy_parts": True})
    assert mod.start() is True
    end = [e for e in _group_events(lg) if e["event_type"] == "group_end"]
    assert len(end) == 1 and end[0]["outcome"] == "warning"
    assert end[0]["has_warning"] is True
    warnings = [r["message"] for r in _log_records(lg, "WARNING")]
    assert any("未买全" in msg and "2 笔" in msg for msg in warnings)


def test_shop_leave_unconfirmed_is_warning(log_env, monkeypatch):
    ctx, _graphs, lg = log_env
    _install_buyer(monkeypatch, ctx, outcome="completed",
                   range_confirmed=True, leave_ok=False, purchased=1)
    mod = m.MotorcadeModule(ctx)
    mod.set_module_config({"auto_buy_parts": True})
    assert mod.start() is True
    end = [e for e in _group_events(lg) if e["event_type"] == "group_end"]
    assert len(end) == 1 and end[0]["outcome"] == "warning"
    warnings = [r["message"] for r in _log_records(lg, "WARNING")]
    assert any("退回大厅未确认" in msg and "1 笔" in msg for msg in warnings)
    reports = [r for r in _log_records(lg) if r["fields"]["layer"] == "report"]
    assert len(reports) == 1 and "退回大厅未确认" in reports[0]["message"]


def test_shop_exception_degrades_to_warning(log_env, monkeypatch):
    """商店段异常只降级：整卡 warning，不产生 ERROR，也不让整轮失败。"""
    ctx, _graphs, lg = log_env

    class _BrokenBuyer:
        def __init__(self, **kwargs) -> None:
            raise RuntimeError("弹窗没识别出来")

    monkeypatch.setattr(m.shop_flow, "ShopBuyer", _BrokenBuyer)
    monkeypatch.setattr(m, "load_scan_params", lambda: {}, raising=False)
    mod = m.MotorcadeModule(ctx)
    mod.set_module_config({"auto_buy_parts": True})
    assert mod.start() is True
    end = [e for e in _group_events(lg) if e["event_type"] == "group_end"]
    assert len(end) == 1 and end[0]["outcome"] == "warning"
    assert not _log_records(lg, "ERROR")
    assert any("商店异常" in r["message"] for r in _log_records(lg, "WARNING"))
    reports = [r for r in _log_records(lg) if r["fields"]["layer"] == "report"]
    assert len(reports) == 1 and reports[0]["message"] == "收菜已完成；商店异常，已跳过"


@pytest.mark.parametrize("outcome,purchased,reason", [
    ("enter_failed", 0, "未能进入商店"),
    ("shelf_unreadable", 0, "未读到货架"),
    ("shelf_blank", 0, "货架没读到可判读的信息"),
    ("purchase_unknown", 1, "有商品购买结果未确认"),
    ("purchase_unconfirmed", 1, "买完后界面未确认恢复"),
    ("purchase_limit", 1, "购买笔数到上限"),
    ("deadline", 1, "商店超时"),
])
def test_shop_reason_maps_to_warning_report(log_env, monkeypatch,
                                            outcome, purchased, reason):
    """每个商店收口原因都落到同一张卡的 WARNING 汇报，并带已确认笔数。"""
    ctx, _graphs, lg = log_env
    _install_buyer(monkeypatch, ctx, outcome=outcome, range_confirmed=False,
                   leave_ok=None, purchased=purchased, run_ok=False)
    mod = m.MotorcadeModule(ctx)
    mod.set_module_config({"auto_buy_parts": True})
    assert mod.start() is True
    end = [e for e in _group_events(lg) if e["event_type"] == "group_end"]
    assert len(end) == 1 and end[0]["outcome"] == "warning"
    assert end[0]["has_warning"] is True
    reports = [r for r in _log_records(lg) if r["fields"].get("layer") == "report"]
    assert len(reports) == 1
    assert reason in reports[0]["message"]
    if purchased:
        assert f"已买 {purchased} 笔" in reports[0]["message"]
