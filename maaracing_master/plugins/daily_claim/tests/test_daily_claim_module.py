# -*- coding: utf-8 -*-
"""每日奖励领取模块契约：身份、离线形态、资源存在性、一次运行一张业务卡。

业务卡口径（L1）见 apps/MaaRacingMaster.Shell/frontend/README.md「运行日志卡片」：
``group_start`` 建卡、卡头取 ``fields.module_name``、``group_end`` 带插件提交的终态。
"""

from __future__ import annotations

import types

import pytest

from maaracing_master.plugins.daily_claim import PLUGIN_DIR
from maaracing_master.plugins.daily_claim import module as m


def test_identity() -> None:
    assert m.DailyClaimModule.ID == "daily_claim"
    assert m.DailyClaimModule.NAME == "每日奖励领取"


def test_offline_instance_has_no_stage() -> None:
    mod = m.DailyClaimModule(None)
    assert mod.current_stage is None


def test_required_assets_exist() -> None:
    for rel in m.DailyClaimModule.REQUIRED_ASSETS:
        assert (PLUGIN_DIR / rel).is_file(), f"缺少骨架资源: {rel}"


# ---------------------------------------------------------------------------
#  业务卡：一次运行一张，终态由模块提交，正文全部归卡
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
    """记录桩：group() 开卡，log() 收散行，便于断言「正文是否都归卡」。"""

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


class _Graph:
    """按脚本返回 (ok, last_outcome)；记录组号同步便于断言归属透传。"""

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

    def run(self, entry, reached=None, deadline_s=None) -> bool:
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
def rec(monkeypatch):
    r = _Logger()
    monkeypatch.setattr(m, "logger", r)
    monkeypatch.setattr(m, "NavGraph", _Graph)
    return r


def test_start_opens_one_card_and_ends_success(rec):
    _Graph.plan = [(True, "reached")]
    mod = m.DailyClaimModule(_ctx())
    assert mod.start() is True

    assert len(rec.starts) == 1, "一次运行只许开一张业务卡"
    gid, title, kind, fields = rec.starts[0]
    assert title == "[每日奖励领取]" and kind == "session"
    assert fields["module_name"] == mod.NAME
    assert rec.ends == [(gid, "success")]
    assert _Graph.last.syncs[0] == gid, "组号必须同步给导航图"
    assert _Graph.last.syncs[-1] is None, "收卡后要把组号从图上摘掉"
    assert all(row[0] == gid for row in rec.body), "正文不得散成裸行"
    assert rec.lines == [], "开组后的日志不得再落裸行"
    reports = [row for row in rec.body if row[3].get("layer") == "report"]
    assert reports and "已完成" in reports[0][2]


def test_degraded_run_ends_warning_but_returns_true(rec):
    _Graph.plan = [(False, "no_progress")]
    mod = m.DailyClaimModule(_ctx())
    assert mod.start() is True, "页面认不出不等于硬故障，队列必须继续"
    gid = rec.starts[0][0]
    assert rec.ends == [(gid, "warning")]
    warnings = [row for row in rec.body if row[1] == "WARNING"]
    assert warnings and "未确认完成" in warnings[0][2]


def test_user_stop_ends_incomplete_and_returns_false(rec):
    _Graph.plan = [(False, "stopped")]
    mod = m.DailyClaimModule(_ctx())
    assert mod.start() is False
    gid = rec.starts[0][0]
    assert rec.ends == [(gid, "incomplete")]
    assert [row for row in rec.body if row[1] == "WARNING"] == [], \
        "玩家主动停止不是故障，不得写成警告"


def test_graph_load_failure_ends_failure(rec):
    _Graph.plan = [(False, "load_failed")]
    mod = m.DailyClaimModule(_ctx())
    assert mod.start() is False
    gid = rec.starts[0][0]
    assert rec.ends == [(gid, "failure")]
    errors = [row for row in rec.body if row[1] == "ERROR"]
    assert errors and "导航图加载失败" in errors[0][2]


def test_card_never_dangles_when_run_raises(rec):
    class _Boom(_Graph):
        def run(self, *args, **kwargs):
            raise RuntimeError("boom")

    _Boom.plan = [(True, "reached")]
    m.NavGraph = _Boom
    mod = m.DailyClaimModule(_ctx())
    with pytest.raises(RuntimeError):
        mod.start()
    gid = rec.starts[0][0]
    assert rec.ends == [(gid, "failure")], "异常路径也必须收卡，不能悬空"
