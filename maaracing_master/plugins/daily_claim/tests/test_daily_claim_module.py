# -*- coding: utf-8 -*-
"""每日奖励领取模块契约：身份、离线形态、资源存在性、一次运行一张业务卡。

业务卡口径（L1）见 apps/MaaRacingMaster.Shell/frontend/README.md「运行日志卡片」：
``group_start`` 建卡、卡头取 ``fields.module_name``、``group_end`` 带插件提交的终态。
"""

from __future__ import annotations

import json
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


def test_daily_task_page_anchors_match_real_layout() -> None:
    """2026-12-10 真机：标题「每日任务」在 (0.63-0.70, 0.17-0.22)，左侧页签在 y≈0.65。

    首版 ROI 分别只到 (0.68, 0.19) 与 y 0.47，整页认不出，点开赛季合约后停在任务页。
    宝箱可领状态原用纯黄色补丁模板，真机最高分仅 0.63，改为同区 HSV 黄色计数。
    """
    graph = json.loads(
        (PLUGIN_DIR / "resources/pipeline/daily_claim.json").read_text(encoding="utf-8"))
    page = graph["daily_claim.每日任务页"]["recognition"]["param"]
    page_param = page["custom_recognition_param"]
    assert page_param["roi"][2] >= 0.70 and page_param["roi"][3] >= 0.21
    tab = graph["daily_claim.每日任务页签"]["recognition"]["param"]
    assert tab["custom_recognition_param"]["roi"][1] >= 0.60
    chest = graph["daily_claim.spec.chest_claimable"]["recognition"]["param"]
    assert chest["custom_recognition"] == "MaaRM_ColorMatch"
    assert chest["custom_recognition_param"]["count"] >= 1000


def test_unknown_page_advance_is_narrow_and_gated() -> None:
    """未知页兜底只认「继续」：本模块不替玩家做进入/领取/确认类决定。

    2026-12-10 真机：一键领取后弹出合约「等级提升」页，右下角是「继续」，中下方是
    「前往购买」；模块当时没有任何兜底，整页停住。收窄到一个词 + core 默认黑名单
    （「购买」在列）后，只会点继续。
    """
    graph = json.loads(
        (PLUGIN_DIR / "resources/pipeline/daily_claim.json").read_text(encoding="utf-8"))
    nxt = graph["daily_claim.boot"]["next"]
    assert nxt[-1] == "daily_claim.advance.gate"
    assert "daily_claim.advance" not in nxt, "未知页 OCR 不能直接挂在汇聚节点每轮候选里"
    gate = graph["daily_claim.advance.gate"]
    assert gate["next"] == ["daily_claim.advance", "daily_claim.boot"]
    assert gate["on_error"] == ["daily_claim.boot"]
    assert gate["post_delay"] >= 1000
    assert gate["timeout"] >= 3000
    adv = graph["daily_claim.advance"]["recognition"]["param"]
    param = adv["custom_recognition_param"]
    assert adv["custom_recognition"] == "MaaRM_Advance"
    assert param["words"] == ["继续"]
    for risky in ("领取", "进入", "确定", "确认", "下一步"):
        assert risky not in param["words"]
    assert param["zone"][1] >= 0.45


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
        self.ctx = ctx
        self.results = list(type(self).plan)
        self.last_outcome = None
        self.log_group = None
        self.syncs = []
        self.entries = []
        self.plugins = []
        type(self).last = self

    def add_plugin(self, pipeline_dir, image_dir) -> None:
        self.plugins.append((pipeline_dir, image_dir))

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
    monkeypatch.setattr(m, "prepare_hall", lambda graph, **kw: True,
                        raising=False)
    return r


def test_startup_bundle_mounted_and_pre_clean_before_boot(rec, monkeypatch):
    from maaracing_master.core.builtin_steps import STARTUP_PIPELINE
    order = []
    calls = []

    def fake_prepare(graph, **kw):
        calls.append(kw)
        order.append("prepare")
        return True

    monkeypatch.setattr(m, "prepare_hall", fake_prepare, raising=False)
    orig_run = _Graph.run

    def tracked_run(self, entry, *args, **kwargs):
        order.append("run")
        return orig_run(self, entry, *args, **kwargs)

    monkeypatch.setattr(_Graph, "run", tracked_run)
    _Graph.plan = [(True, "reached")]
    mod = m.DailyClaimModule(_ctx())
    assert mod.start() is True
    assert order[:2] == ["prepare", "run"]
    assert len(calls) == 1 and calls[0]["accept_anchors"]
    assert STARTUP_PIPELINE in [p[0] for p in _Graph.last.plugins]


def test_pre_clean_stop_aborts_without_running_business(rec, monkeypatch):
    def stop_in_prepare(graph, **kw):
        graph.ctx.lifecycle.running = False
        return False

    monkeypatch.setattr(m, "prepare_hall", stop_in_prepare, raising=False)
    _Graph.plan = [(True, "reached")]
    mod = m.DailyClaimModule(_ctx())
    assert mod.start() is False
    assert _Graph.last.entries == []
    assert rec.ends and rec.ends[-1][1] == "incomplete"


def test_pre_clean_timeout_falls_through_to_business_boot(rec, monkeypatch):
    monkeypatch.setattr(m, "prepare_hall", lambda graph, **kw: False,
                        raising=False)
    _Graph.plan = [(True, "reached")]
    mod = m.DailyClaimModule(_ctx())
    assert mod.start() is True
    assert _Graph.last.entries == ["daily_claim.boot"]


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
