# -*- coding: utf-8 -*-
"""车队经理日常模块契约：身份、离线形态、资源存在性、业务卡与流水。

业务卡口径（L1）见 apps/MaaRacingMaster.Shell/frontend/README.md「运行日志卡片」；
流水口径见 core/trace_sink.py（每模块一份 JSONL，随日志会话目录落盘）。
"""

from __future__ import annotations

import json
import types

import numpy as np
import pytest

from maaracing_master.core.ocr import OcrBlock
from maaracing_master.plugins.manager_daily import PLUGIN_DIR, tasks
from maaracing_master.plugins.manager_daily import module as m


def test_identity() -> None:
    assert m.ManagerDailyModule.ID == "manager_daily"
    assert m.ManagerDailyModule.NAME == "车队经理日常"


def test_offline_instance_has_no_stage() -> None:
    mod = m.ManagerDailyModule(None)
    assert mod.current_stage is None


def test_required_assets_exist() -> None:
    for rel in m.ManagerDailyModule.REQUIRED_ASSETS:
        assert (PLUGIN_DIR / rel).is_file(), f"缺少骨架资源: {rel}"


def test_task_table_contract() -> None:
    table = tasks.load_task_table()
    assert table["chest_required_completed"] == 6
    assert table["chest_reward"] == {"currency": "Gem", "amount": 210}
    # v1 关注 6 个任务：登录 + 3 场 + 超限 + 策略 + 车手完赛 + 碰撞
    assert len(tasks.v1_task_keys()) == 6
    assert "manager_races_8" not in tasks.v1_task_keys()


def test_pick_weakest_opponent_picks_lowest_power_row() -> None:
    """末位可能是红色强敌：按总战力挑行，不按固定行号。"""
    blocks = [
        OcrBlock("总战力|37095", (0.55, 0.390, 0.63, 0.420)),
        OcrBlock("挑战", (0.790, 0.376, 0.823, 0.411)),
        OcrBlock("总战力|37919", (0.54, 0.510, 0.63, 0.540)),
        OcrBlock("挑战", (0.790, 0.492, 0.823, 0.526)),
        OcrBlock("总战力|60852", (0.54, 0.630, 0.63, 0.650)),
        OcrBlock("挑战", (0.790, 0.606, 0.823, 0.643)),
    ]
    chosen = m.pick_weakest_opponent(blocks)
    assert chosen is not None and chosen.rect == (0.790, 0.376, 0.823, 0.411)


def test_pick_weakest_opponent_requires_power_rows() -> None:
    assert m.pick_weakest_opponent([OcrBlock("挑战", (0.0, 0.0, 1.0, 1.0))]) is None


def test_free_attempts_readout_parses_remaining_and_total() -> None:
    blocks = [OcrBlock("今日免费挑战次数:2/6", (0.73, 0.73, 0.85, 0.77))]
    assert m.free_attempts_readout(blocks) == (2, 6)
    paid = [OcrBlock("今日付费挑战次数:4/4", (0.70, 0.72, 0.90, 0.92))]
    assert m.free_attempts_readout(paid) is None


# ---------------------------------------------------------------------------
#  选对手：绿色优先 + 免费刷新（2026-12-11 真机标定）
# ---------------------------------------------------------------------------

def _row_blocks(powers, counter="免费刷新:6/6"):
    """按真机行距造三行「总战力 + 挑战」，返回 (块表, {战力: 战力框})。"""
    blocks: list[OcrBlock] = []
    rects: dict[int, tuple[float, float, float, float]] = {}
    for power, y in zip(powers, (0.39, 0.51, 0.63), strict=False):
        rect = (0.54, y, 0.63, y + 0.03)
        rects[power] = rect
        blocks.append(OcrBlock(f"总战力|{power}", rect))
        blocks.append(OcrBlock("挑战", (0.790, y - 0.014, 0.823, y + 0.021)))
    if counter is not None:
        blocks.append(OcrBlock(counter, (0.739, 0.283, 0.823, 0.315)))
    return blocks, rects


def test_refresh_readout_only_trusts_free_label() -> None:
    free = [OcrBlock("免费刷新:3/6", (0.739, 0.283, 0.823, 0.315))]
    assert m.refresh_readout(free) == (3, 6)
    # 免费次数用完后按钮转付费口径：读不到就必须停，绝不能按固定坐标去点
    assert m.refresh_block([OcrBlock("钻石刷新", (0.739, 0.283, 0.823, 0.315))]) is None
    assert m.refresh_readout([OcrBlock("钻石刷新", (0.0, 0.0, 1.0, 1.0))]) is None


def test_row_is_weaker_reads_green_text_pixels() -> None:
    frame = np.full((200, 200, 3), 245, dtype=np.uint8)   # RGB 白底
    frame[60:80, 60:140] = (40, 200, 60)                  # 绿字
    assert m.row_is_weaker(frame, (0.25, 0.25, 0.75, 0.45)) is True
    frame[60:80, 60:140] = (220, 40, 40)                  # 红字
    assert m.row_is_weaker(frame, (0.25, 0.25, 0.75, 0.45)) is False
    assert m.row_is_weaker(None, (0.25, 0.25, 0.75, 0.45)) is False


def test_choose_opponent_prefers_green_row(env, monkeypatch):
    """有绿就只打绿，且绿里挑战力最低的一行，不碰红名。"""
    blocks, rects = _row_blocks([51975, 44670, 29700])
    green = {rects[29700]}
    monkeypatch.setattr(m.ManagerDailyModule, "_opponent_snapshot",
                        lambda self: (object(), blocks))
    monkeypatch.setattr(m, "row_is_weaker", lambda frame, rect: rect in green)
    graph = _Graph(None)
    assert m.ManagerDailyModule(_ctx())._choose_opponent(graph) is True
    assert len(graph.clicks) == 1, "有绿时不该刷新，也不该点多行"
    assert graph.clicks[0][2] == (0.790, 0.616, 0.823, 0.651)


def test_choose_opponent_refreshes_until_green(env, monkeypatch):
    """三行全红：先点免费刷新，刷出绿之后打绿。"""
    red_frame, green_frame = object(), object()
    red, _ = _row_blocks([53323, 58439, 74409])
    green, rects = _row_blocks([29700, 44670, 51975], counter="免费刷新:5/6")
    seq = [(red_frame, red), (green_frame, green)]

    def snap(self):
        return seq.pop(0) if seq else (green_frame, green)

    monkeypatch.setattr(m.ManagerDailyModule, "_opponent_snapshot", snap)
    monkeypatch.setattr(m, "_REFRESH_POLL_S", 0.0)
    monkeypatch.setattr(
        m, "row_is_weaker",
        lambda frame, rect: frame is green_frame and rect == rects[29700])
    graph = _Graph(None)
    assert m.ManagerDailyModule(_ctx())._choose_opponent(graph) is True
    assert graph.clicks[0][2] == (0.739, 0.283, 0.823, 0.315), "第一次点击应是免费刷新"
    assert graph.clicks[1][2] == pytest.approx((0.790, 0.376, 0.823, 0.411)), \
        "刷新后应打绿色那一行"


def test_choose_opponent_skips_refresh_when_free_exhausted(env, monkeypatch):
    """免费刷新 0/6：不点刷新，直接按最低战力打（全红也照打）。"""
    blocks, _ = _row_blocks([53323, 58439, 74409], counter="免费刷新:0/6")
    monkeypatch.setattr(m.ManagerDailyModule, "_opponent_snapshot",
                        lambda self: (object(), blocks))
    monkeypatch.setattr(m, "row_is_weaker", lambda frame, rect: False)
    graph = _Graph(None)
    assert m.ManagerDailyModule(_ctx())._choose_opponent(graph) is True
    assert len(graph.clicks) == 1
    assert graph.clicks[0][2] == pytest.approx((0.790, 0.376, 0.823, 0.411)), \
        "应打最低战力那行"


def test_choose_opponent_never_clicks_paid_refresh(env, monkeypatch):
    """按钮转付费口径（读不到免费次数）：一次刷新都不点。"""
    blocks, _ = _row_blocks([53323, 58439, 74409], counter="钻石刷新")
    monkeypatch.setattr(m.ManagerDailyModule, "_opponent_snapshot",
                        lambda self: (object(), blocks))
    monkeypatch.setattr(m, "row_is_weaker", lambda frame, rect: False)
    graph = _Graph(None)
    assert m.ManagerDailyModule(_ctx())._choose_opponent(graph) is True
    assert len(graph.clicks) == 1


def test_refresh_list_requires_free_remaining_to_drop(env, monkeypatch):
    """回归（P0-2 同类错判）：判据必须是「免费余量变小」。OCR 把 3/6 读成 4/6 说明
    这一下没生效或读数飘了，不能因为「读数变了」就算刷新成功。"""
    monkeypatch.setattr(m, "_REFRESH_POLL_S", 0.0)
    monkeypatch.setattr(m, "_REFRESH_TIMEOUT_S", 0.0)
    before, _ = _row_blocks([53323, 58439, 74409], counter="免费刷新:3/6")
    drifted, _ = _row_blocks([53323, 58439, 74409], counter="免费刷新:4/6")
    monkeypatch.setattr(m.ManagerDailyModule, "_opponent_snapshot",
                        lambda self: (object(), drifted))
    mod = m.ManagerDailyModule(_ctx())
    assert mod._refresh_list(_Graph(None), before) is False


def test_refresh_list_unreadable_counter_is_unverified(env, monkeypatch):
    """末次免费刷新点完按钮转付费文案：读数读不到，判据不可核，不能算刷新成功。"""
    monkeypatch.setattr(m, "_REFRESH_POLL_S", 0.0)
    monkeypatch.setattr(m, "_REFRESH_TIMEOUT_S", 0.0)
    before, _ = _row_blocks([53323, 58439, 74409], counter="免费刷新:1/6")
    paid, _ = _row_blocks([29700, 44670, 51975], counter="钻石刷新")
    monkeypatch.setattr(m.ManagerDailyModule, "_opponent_snapshot",
                        lambda self: (object(), paid))
    mod = m.ManagerDailyModule(_ctx())
    assert mod._refresh_list(_Graph(None), before) is False


def test_choose_opponent_repicks_after_unverifiable_refresh(env, monkeypatch):
    """末次免费刷新（判据不可核）后必须重采列表再选对手：拿点击前的旧行去点屏幕上
    已经换掉的新对手会点错行、日志战力也对不上。"""
    monkeypatch.setattr(m, "_REFRESH_POLL_S", 0.0)
    monkeypatch.setattr(m, "_REFRESH_TIMEOUT_S", 0.0)
    red, _ = _row_blocks([53323, 58439, 74409], counter="免费刷新:1/6")
    green, rects = _row_blocks([29700, 44670, 51975], counter="钻石刷新")
    red_frame, green_frame = object(), object()
    seq = [(red_frame, red), (green_frame, green)]

    def snap(self):
        return seq.pop(0) if seq else (green_frame, green)

    monkeypatch.setattr(m.ManagerDailyModule, "_opponent_snapshot", snap)
    monkeypatch.setattr(m, "row_is_weaker",
                        lambda frame, rect: frame is green_frame and rect == rects[29700])
    rec, _ = env
    graph = _Graph(None)
    assert m.ManagerDailyModule(_ctx())._choose_opponent(graph) is True
    assert len(graph.clicks) == 2, "一次刷新 + 一次挑战"
    assert graph.clicks[0][2] == (0.739, 0.283, 0.823, 0.315), "第一次点击是免费刷新"
    assert graph.clicks[1][2] == pytest.approx((0.790, 0.376, 0.823, 0.411)), \
        "刷新后必须点重采出来的绿色行，不能点旧列表的行"
    said = "\n".join(msg for _level, msg in rec.lines)
    assert "免费刷新 0 次" in said, "判据不可核的那一次不能记成刷新成功"


def test_pipeline_handles_confront_dialog() -> None:
    """失败局的「暂避锋芒」模态框必须有节点，否则会冻到比赛段时限。"""
    graph = json.loads(
        (PLUGIN_DIR / "resources/pipeline/manager_daily.json").read_text(encoding="utf-8"))
    node = graph["manager_daily.race.暂避锋芒"]
    assert "manager_daily.spec.confront_title" in node["recognition"]["param"]["all_of"]
    assert "manager_daily.spec.confront_settle" in node["recognition"]["param"]["all_of"]
    assert node["recognition"]["param"]["box_index"] == 1
    assert "manager_daily.race.暂避锋芒" in graph["manager_daily.race_boot"]["next"]
    assert "manager_daily.race.暂避锋芒" in graph["manager_daily.race_active_boot"]["next"]


def test_pipeline_handles_network_retry_and_direct_return() -> None:
    """赛中「目前网络不顺畅」提示框与跳过结算直回列表/主页的两处出口。

    1. 提示框与启动链重启提示共用贴右确认框控件，必须同帧认正文 + 复用
       `startup.spec.restart_button`（防错点其他确认钮、也防误点重启框），并排在
       `race_boot` 与 `race_active_boot` 候选首位；
    2. 刚点「挑战」时选对手弹窗会在屏幕上多留约 3s，所以入口 `race_boot` 不得直接
       挂 `一场完成`（防第 0 帧误判完赛）；任一赛中节点命中后切入 `race_active_boot`，
       由末尾的 `一场完成` 兜住跳过结算页直接回到选对手/竞技场主页的情况。
    """
    from maaracing_master.core.builtin_steps import STARTUP_PIPELINE

    graph = json.loads(
        (PLUGIN_DIR / "resources/pipeline/manager_daily.json").read_text(encoding="utf-8"))
    startup = json.loads(STARTUP_PIPELINE.read_text(encoding="utf-8"))

    node = graph["manager_daily.race.网络提示确认"]
    assert node["recognition"]["type"] == "And"
    assert node["recognition"]["param"]["all_of"] == [
        "manager_daily.spec.network_retry_text",
        "startup.spec.restart_button",
    ]
    assert node["recognition"]["param"]["box_index"] == 1
    btn_spec = startup["startup.spec.restart_button"]
    btn_rec = btn_spec["recognition"]["param"]["custom_recognition_param"]
    assert btn_rec["expected"] == ["确认"]
    assert btn_rec["on_tie"] == "abstain"
    assert btn_rec["roi"] == [0.64, 0.59, 0.92, 0.73]

    spec = graph["manager_daily.spec.network_retry_text"]
    assert spec["attach"]["_anchor_only"] is True
    rec = spec["recognition"]["param"]["custom_recognition_param"]
    assert rec["expected"] == ["目前网络不顺畅"]
    assert rec["on_tie"] == "abstain"
    assert rec["roi"] == (
        startup["startup.spec.restart_text"]["recognition"]["param"]
        ["custom_recognition_param"]["roi"]
    )

    boot_next = graph["manager_daily.race_boot"]["next"]
    active_next = graph["manager_daily.race_active_boot"]["next"]
    assert boot_next[0] == "manager_daily.race.网络提示确认"
    assert active_next[0] == "manager_daily.race.网络提示确认"
    assert "manager_daily.一场完成" not in boot_next
    assert active_next[-1] == "manager_daily.一场完成"
    assert "manager_daily.race_active_boot" not in graph["manager_daily.race_active_boot"]["next"]
    assert graph["manager_daily.race_active_boot"]["attach"].get("_entry") is not True

    for name in (
        "manager_daily.race.网络提示确认",
        "manager_daily.race.奖励弹窗",
        "manager_daily.race.暂避锋芒",
        "manager_daily.比赛跳过",
        "manager_daily.比赛加速",
        "manager_daily.结算下一步",
    ):
        assert graph[name]["next"] == ["manager_daily.race_active_boot"], name
        assert graph[name]["on_error"] == ["manager_daily.race_active_boot"], name
    assert graph["manager_daily.结算退出"]["next"] == ["manager_daily.一场完成"]
    assert graph["manager_daily.结算退出"]["on_error"] == ["manager_daily.race_active_boot"]


def test_daily_target_completed_skips_races(env, monkeypatch):
    """免费剩 2/6 表示今天已挑战 4 场，达到 4 场目标后不再点挑战。"""
    rec, trace = env
    free_text = OcrBlock("今日免费挑战次数:2/6", (0.73, 0.73, 0.85, 0.77))
    monkeypatch.setattr(
        m, "get_det_engine",
        lambda: types.SimpleNamespace(
            recognize_blocks_in=lambda *a, **k: [free_text]))
    ctx = _ctx()
    ctx.capture = types.SimpleNamespace(
        frame_with_age=lambda: (object(), 0, 0, 0.0))
    _Graph.plan = [(True, "reached"), (True, "reached")]   # 入口 + 回大厅
    mod = m.ManagerDailyModule(ctx)
    assert mod.start() is True
    rows = [r for r in trace.rows if r["kind"] == "race"]
    assert len(rows) == 1 and rows[0]["ok"] is False
    assert rows[0]["outcome"] == "daily_done"
    assert trace.rows[-1]["races_done"] == 0


def test_daily_target_tops_up_from_used_attempts(env, monkeypatch):
    """免费剩 5/6 表示今天已挑战 1 场，本次补 3 场到 4 场目标。"""
    rec, trace = env
    free_text = OcrBlock("今日免费挑战次数:5/6", (0.73, 0.73, 0.85, 0.77))
    monkeypatch.setattr(
        m, "get_det_engine",
        lambda: types.SimpleNamespace(
            recognize_blocks_in=lambda *a, **k: [free_text]))
    ctx = _ctx()
    ctx.capture = types.SimpleNamespace(
        frame_with_age=lambda: (object(), 0, 0, 0.0))
    _Graph.plan = [(True, "reached")] * 6 + [(True, "reached")]
    mod = m.ManagerDailyModule(ctx)
    assert mod.start() is True
    rows = [r for r in trace.rows if r["kind"] == "race"]
    assert [r["race_no"] for r in rows] == [1, 2, 3]
    assert all(r["ok"] for r in rows)
    assert trace.rows[-1]["races_done"] == 3


# ---------------------------------------------------------------------------
#  业务卡与流水：一次运行一张卡，逐场写一行流水
# ---------------------------------------------------------------------------

class _Handle:
    def __init__(self, rec, gid):
        self._rec = rec
        self._gid = gid
        self.id = gid

    def log(self, msg, level="INFO", fields=None) -> None:
        self._rec.body.append((self._gid, level, msg, dict(fields or {})))

    def end(self, outcome=None) -> None:
        self._rec.ends.append((self._gid, outcome))


class _Logger:
    def __init__(self) -> None:
        self.starts = []
        self.body = []
        self.ends = []
        self.lines = []
        self._n = 0

    def log(self, msg, level="INFO", channel=None, **kw) -> None:
        self.lines.append((level, msg))

    def group(self, title, kind=None, channel=None, fields=None):
        self._n += 1
        gid = f"g-{self._n}"
        self.starts.append((gid, title, kind, dict(fields or {})))
        return _Handle(self, gid)


class _Trace:
    """流水桩：记录 run_id、阶段开合与数据行。"""

    def __init__(self) -> None:
        self.run_id = None
        self.stages = []
        self.rows = []

    def set_run_id(self, run_id) -> None:
        self.run_id = run_id

    def begin_stage(self, stage_id) -> None:
        self.stages.append(("begin", stage_id))

    def end_stage(self, stage_id) -> None:
        self.stages.append(("end", stage_id))

    def append(self, row, fid=None) -> None:
        self.rows.append(dict(row))


class _Graph:
    """按脚本返回 (ok, last_outcome)；选对手点击恒成功。"""

    plan: list[tuple[bool, str]] = []
    last: _Graph | None = None

    def __init__(self, ctx):
        self.ctx = ctx
        self.results = list(type(self).plan)
        self.last_outcome = None
        self.log_group = None
        self.syncs = []
        self.entries = []
        self.clicks = []
        self.plugins = []
        type(self).last = self

    def add_plugin(self, pipeline_dir, image_dir) -> None:
        self.plugins.append((pipeline_dir, image_dir))

    def set_log_group(self, gid) -> None:
        self.log_group = gid
        self.syncs.append(gid)

    def run(self, entry, reached=None, deadline_s=None, terminals=None) -> bool:
        self.entries.append(entry)
        ok, self.last_outcome = self.results.pop(0)
        return ok

    def click(self, cx, cy, box_norm, timeout_s) -> bool:
        self.clicks.append((cx, cy, box_norm))
        return True

    def request_stop(self) -> None:
        pass

    def shutdown(self) -> bool:
        return True


def _ctx():
    return types.SimpleNamespace(
        connect=lambda: True,
        check_window_aspect=lambda: True,
        lifecycle=types.SimpleNamespace(running=True, request_stop=lambda: None),
        capture=types.SimpleNamespace(frame_with_age=lambda: (None, 0, 0, 0.0)),
    )


@pytest.fixture
def env(monkeypatch):
    rec = _Logger()
    trace = _Trace()
    monkeypatch.setattr(m, "logger", rec)
    monkeypatch.setattr(m, "NavGraph", _Graph)
    monkeypatch.setattr(m, "get_trace_sink", lambda name: trace)
    monkeypatch.setattr(m, "prepare_hall", lambda graph, **kw: True,
                        raising=False)
    return rec, trace


def test_startup_bundle_mounted_and_pre_clean_before_first_boot(env, monkeypatch):
    from maaracing_master.core.builtin_steps import STARTUP_PIPELINE
    order = []
    calls = []

    def fake_prepare(graph, **kw):
        calls.append(kw)
        order.append("prepare")
        return True

    monkeypatch.setattr(m, "prepare_hall", fake_prepare, raising=False)
    _Graph.plan = [(True, "reached")] * 8 + [(True, "reached")]
    mod = m.ManagerDailyModule(_ctx())
    orig_run = _Graph.run

    def tracked_run(self, entry, *args, **kwargs):
        order.append("run")
        return orig_run(self, entry, *args, **kwargs)

    monkeypatch.setattr(_Graph, "run", tracked_run)
    assert mod.start() is True
    assert order[0] == "prepare" and order[1] == "run"
    assert len(calls) == 1 and calls[0]["accept_anchors"], (
        "起跑前清场必须带业务可接手锚点")
    assert STARTUP_PIPELINE in [p[0] for p in _Graph.last.plugins]


def test_pre_clean_stop_aborts_without_running_business(env, monkeypatch):
    rec, _trace = env

    def stop_in_prepare(graph, **kw):
        graph.ctx.lifecycle.running = False
        return False

    monkeypatch.setattr(m, "prepare_hall", stop_in_prepare, raising=False)
    _Graph.plan = [(True, "reached")]
    ctx = _ctx()
    mod = m.ManagerDailyModule(ctx)
    assert mod.start() is False
    assert _Graph.last.entries == []
    assert rec.ends and rec.ends[-1][1] == "incomplete"


def test_pre_clean_timeout_falls_through_to_business_boot(env, monkeypatch):
    monkeypatch.setattr(m, "prepare_hall", lambda graph, **kw: False,
                        raising=False)
    _Graph.plan = [(True, "reached")] * 8 + [(True, "reached")]
    mod = m.ManagerDailyModule(_ctx())
    assert mod.start() is True, "清场超时未停止时应降级交棒给原业务入口，不硬中止"


def test_four_races_open_one_card_and_end_success(env):
    rec, trace = env
    # 每场两段跑图（进选对手页 + 比赛段），最后一段是回大厅
    _Graph.plan = [(True, "reached")] * 8 + [(True, "reached")]
    mod = m.ManagerDailyModule(_ctx())
    assert mod.start() is True

    assert len(rec.starts) == 1, "一次运行只许开一张业务卡"
    gid, title, kind, fields = rec.starts[0]
    assert title == "[车队经理日常]" and kind == "session"
    assert fields["module_name"] == mod.NAME
    assert rec.ends == [(gid, "success")]
    assert _Graph.last.syncs[0] == gid, "组号必须同步给导航图"
    assert _Graph.last.syncs[-1] is None, "收卡后要把组号从图上摘掉"
    assert all(row[0] == gid for row in rec.body), "正文不得散成裸行"
    assert rec.lines == []

    race_rows = [r for r in trace.rows if r["kind"] == "race"]
    assert len(race_rows) == 4
    assert [r["race_no"] for r in race_rows] == [1, 2, 3, 4]
    assert all(r["ok"] is True and "elapsed_ms" in r for r in race_rows)
    assert trace.rows[-1]["kind"] == "run_summary"
    assert trace.rows[-1]["races_done"] == 4
    assert trace.stages[:2] == [("begin", "race-1"), ("end", "race-1")]
    assert trace.run_id, "每次运行要有自己的 run_id，便于按次对表"


def test_paid_exhausted_ends_warning_and_keeps_queue(env):
    rec, trace = env
    _Graph.plan = [(False, "paid_exhausted"), (True, "reached")]
    mod = m.ManagerDailyModule(_ctx())
    assert mod.start() is True, "没做满是降级，不得中止整轮"
    gid = rec.starts[0][0]
    assert rec.ends == [(gid, "warning")]
    warnings = [row for row in rec.body if row[1] == "WARNING"]
    assert warnings and "免费次数用完" in warnings[0][2]
    assert trace.rows[-1]["outcome"] == "warning"


def test_race_failure_ends_warning(env):
    rec, _trace = env
    _Graph.plan = [(True, "reached"), (False, "no_progress"), (True, "reached")]
    mod = m.ManagerDailyModule(_ctx())
    assert mod.start() is True
    gid = rec.starts[0][0]
    assert rec.ends == [(gid, "warning")]


def test_user_stop_ends_incomplete(env):
    rec, trace = env
    _Graph.plan = [(False, "stopped")]
    mod = m.ManagerDailyModule(_ctx())
    assert mod.start() is False
    gid = rec.starts[0][0]
    assert rec.ends == [(gid, "incomplete")]
    assert trace.rows[-1]["kind"] == "run_summary"
    assert trace.rows[-1]["outcome"] == "incomplete"


def test_graph_load_failure_ends_failure(env):
    rec, _trace = env
    _Graph.plan = [(False, "load_failed")]
    mod = m.ManagerDailyModule(_ctx())
    assert mod.start() is False
    gid = rec.starts[0][0]
    assert rec.ends == [(gid, "failure")]


def test_return_hall_unconfirmed_ends_warning(env):
    rec, _trace = env
    _Graph.plan = [(True, "reached")] * 8 + [(False, "no_progress")]
    mod = m.ManagerDailyModule(_ctx())
    assert mod.start() is True
    gid = rec.starts[0][0]
    assert rec.ends == [(gid, "warning")]
    warnings = [row for row in rec.body if row[1] == "WARNING"]
    assert any("回经理大厅未确认" in row[2] for row in warnings)
