# -*- coding: utf-8 -*-
"""车队经理日常模块契约：身份、离线形态、资源存在性、业务卡与流水。

业务卡口径（L1）见 apps/MaaRacingMaster.Shell/frontend/README.md「运行日志卡片」；
流水口径见 core/trace_sink.py（每模块一份 JSONL，随日志会话目录落盘）。
"""

from __future__ import annotations

import types

import pytest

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
    """按脚本返回 (ok, last_outcome)；最后一个结果给回大厅段。"""

    plan: list[tuple[bool, str]] = []
    last: _Graph | None = None

    def __init__(self, ctx):
        self.results = list(type(self).plan)
        self.last_outcome = None
        self.log_group = None
        self.syncs = []
        self.entries = []
        type(self).last = self

    def add_plugin(self, *args, **kwargs) -> None:
        pass

    def set_log_group(self, gid) -> None:
        self.log_group = gid
        self.syncs.append(gid)

    def run(self, entry, reached=None, deadline_s=None, terminals=None) -> bool:
        self.entries.append(entry)
        ok, self.last_outcome = self.results.pop(0)
        return ok

    def request_stop(self) -> None:
        pass

    def shutdown(self) -> bool:
        return True


def _ctx():
    return types.SimpleNamespace(
        connect=lambda: True,
        check_window_aspect=lambda: True,
        lifecycle=types.SimpleNamespace(running=True, request_stop=lambda: None),
    )


@pytest.fixture
def env(monkeypatch):
    rec = _Logger()
    trace = _Trace()
    monkeypatch.setattr(m, "logger", rec)
    monkeypatch.setattr(m, "NavGraph", _Graph)
    monkeypatch.setattr(m, "get_trace_sink", lambda name: trace)
    return rec, trace


def test_three_races_open_one_card_and_end_success(env):
    rec, trace = env
    _Graph.plan = [(True, "reached")] * 3 + [(True, "reached")]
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
    assert len(race_rows) == 3
    assert [r["race_no"] for r in race_rows] == [1, 2, 3]
    assert all(r["ok"] is True and "elapsed_ms" in r for r in race_rows)
    assert trace.rows[-1]["kind"] == "run_summary"
    assert trace.rows[-1]["races_done"] == 3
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
    _Graph.plan = [(False, "no_progress"), (True, "reached")]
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
    _Graph.plan = [(True, "reached")] * 3 + [(False, "no_progress")]
    mod = m.ManagerDailyModule(_ctx())
    assert mod.start() is True
    gid = rec.starts[0][0]
    assert rec.ends == [(gid, "warning")]
    warnings = [row for row in rec.body if row[1] == "WARNING"]
    assert warnings and "回经理大厅未确认" in warnings[0][2]
