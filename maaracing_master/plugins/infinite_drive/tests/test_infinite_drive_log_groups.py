# -*- coding: utf-8 -*-
"""无限驾驶轮次卡边界与终态验收。

锁五件事：
1. _tlog 开组期间归当前组，组终态按组内 ERROR/WARNING 自动推导；
2. logger 无 group()（测试桩）时 _open_grp 回退 legacy 单行；
3. 停止路径显式 incomplete 与组内错误并存；
4. 一轮一张卡：首轮前失败无组 ERROR、首轮前停止零轮卡、选卡与驾驶只写
   阶段进度，每个 group_start 恰有一个 group_end；
5. 轮尾显式终态：success / warning / failure / incomplete。

结构锁本身在 tests/test_log_attribution.py + tests/log_sites.py，此处只验行为。
"""
from types import SimpleNamespace

import pytest

from maaracing_master.core.logger import Logger
from maaracing_master.core.nav_graph import ProbeOutcome
from maaracing_master.plugins.infinite_drive import module as imod


def _recs(lg):
    return [r for _s, r in lg._lines]


def _module():
    return imod.InfiniteDriveModule(None)


def _group_pairs(recs):
    """返回 {group_id: [event_type, ...]}，供「恰一开一合」断言复用。"""
    pairs: dict[str, list[str]] = {}
    for rec in recs:
        if rec["event_type"] in ("group_start", "group_end"):
            pairs.setdefault(rec["group_id"], []).append(rec["event_type"])
    return pairs


def _assert_all_paired(recs):
    pairs = _group_pairs(recs)
    assert pairs, "本用例应至少产生一个组"
    for gid, events in pairs.items():
        assert events == ["group_start", "group_end"], (gid, events)


class _FlowCtx:
    lifecycle = SimpleNamespace(running=True, sleep=lambda _seconds: True)


class _AllOkGraph:
    """所有动作成功、所有只读探测 MISS：轮次走自然收尾。"""

    def run(self, *_args, **_kwargs) -> bool:
        return True

    def probe(self, *_args, **_kwargs):
        return ProbeOutcome.MISS

    def set_log_group(self, _gid) -> None:
        pass


class _ModeGraph(_AllOkGraph):
    def probe(self, node, **_kwargs):
        return ProbeOutcome.HIT if node == imod._MODE_ANCHOR else ProbeOutcome.MISS


def _flow_module(monkeypatch, *, round_total: int = 1):
    m = _module()
    m.ctx = _FlowCtx()
    m._running = True
    m._graph = _AllOkGraph()
    m._round_total = round_total
    monkeypatch.setattr(m, "_pick_cards", lambda phase: True)
    monkeypatch.setattr(m, "_drive", lambda phase: True)
    monkeypatch.setattr(m, "_run_step", lambda node, stage: True)
    monkeypatch.setattr(m, "_read_settlement", lambda: None)
    monkeypatch.setattr(m, "_read_level", lambda: 1)
    return m


def _round_ends(lg):
    return [r for r in _recs(lg) if r["event_type"] == "group_end"]


# ---------- 底层开合与幂等 ----------

def test_tlog_routes_to_open_group_and_derives_warning(tmp_path, monkeypatch):
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _module()
    m._open_grp("[极速狂飙] 第 1 轮", "session")
    m._tlog("已进入驾驶页")
    m._tlog("录制器启动失败", "WARNING")
    m._end_grp()
    recs = _recs(lg)
    assert [r["event_type"] for r in recs] == ["group_start", "log", "log", "group_end"]
    gid = recs[0]["group_id"]
    assert recs[1]["group_id"] == gid and recs[2]["group_id"] == gid
    assert recs[0]["kind"] == "session" and recs[0]["outcome"] == "running"
    end = recs[-1]
    assert end["outcome"] == "warning" and end["has_warning"] is True


def test_open_grp_falls_back_without_group_api(monkeypatch):
    class _Recorder:
        def __init__(self):
            self.lines = []

        def log(self, msg, level="INFO", channel=None):
            self.lines.append((level, str(msg)))

    rec = _Recorder()
    monkeypatch.setattr(imod, "logger", rec)
    m = _module()
    m._open_grp("[极速狂飙] 第 1 轮（录制开）", "session")
    assert rec.lines == [("INFO", "[极速狂飙] 第 1 轮（录制开）")]
    assert m._log_grp is None                                 # 不持有句柄
    m._tlog("普通行", "WARNING")
    assert ("WARNING", "普通行") in rec.lines


def test_stop_path_incomplete_keeps_error_flag(tmp_path, monkeypatch):
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _module()
    m._open_grp("第 1 轮", "session")
    m._tlog("深度模型初始化失败", "ERROR")
    m._end_grp("incomplete")
    end = [r for r in _recs(lg) if r["event_type"] == "group_end"][-1]
    assert end["outcome"] == "incomplete" and end["has_error"] is True


def test_group_id_synced_to_nav_graph(tmp_path, monkeypatch):
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _module()
    seen = []
    m._graph = SimpleNamespace(set_log_group=seen.append)
    m._open_grp("第 1 轮", "session")
    assert seen[-1] == m._log_grp.id
    m._end_grp()
    assert seen[-1] is None


def test_end_grp_is_idempotent(tmp_path, monkeypatch):
    """重复收组不产生迟到 end：首调定终态，再调空转。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _module()
    m._open_grp("第 1 轮", "session")
    m._end_grp()
    m._end_grp("incomplete")
    ends = _round_ends(lg)
    assert [r["outcome"] for r in ends] == ["success"]
    assert lg._groups == {}


# ---------- 首轮前的启动故障与停止 ----------

def test_start_graph_load_failure_logs_without_group(tmp_path, monkeypatch):
    """首轮前图加载失败：无组 ERROR 落「其他日志」，不产生轮卡。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)

    class _Graph:
        def __init__(self, _ctx):
            pass

        def add_plugin(self, *_args):
            pass

        def load(self):
            return False

        def set_log_group(self, _gid):
            pass

    monkeypatch.setattr(imod, "NavGraph", _Graph)
    ctx = SimpleNamespace(connect=lambda: True, check_window_aspect=lambda: True,
                          lifecycle=SimpleNamespace(running=True,
                                                    sleep=lambda _s: True))
    m = imod.InfiniteDriveModule(ctx)
    assert m.start() is False
    recs = _recs(lg)
    assert [r["event_type"] for r in recs] == ["log"]
    assert recs[0]["group_id"] is None and recs[0]["level"] == "ERROR"
    assert "资源加载失败" in recs[0]["message"]
    assert m._log_grp is None and lg._groups == {}


def test_start_lane_drive_failure_logs_without_group(tmp_path, monkeypatch):
    """首轮前自动驾驶启动失败：同样无组 ERROR，不提前开轮卡。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)

    class _Graph:
        def __init__(self, _ctx):
            pass

        def add_plugin(self, *_args):
            pass

        def load(self):
            return True

        def set_log_group(self, _gid):
            pass

    class _BoomLaneDrive:
        def start(self):
            raise RuntimeError("模型缺失")

        def stop(self):
            pass

    monkeypatch.setattr(imod, "NavGraph", _Graph)
    monkeypatch.setattr(imod, "LaneDrive", _BoomLaneDrive)
    ctx = SimpleNamespace(connect=lambda: True, check_window_aspect=lambda: True,
                          lifecycle=SimpleNamespace(running=True,
                                                    sleep=lambda _s: True))
    m = imod.InfiniteDriveModule(ctx)
    m.set_module_config({"drive_mode": "depth"})
    assert m.start() is False
    recs = _recs(lg)
    assert [r["event_type"] for r in recs] == ["log"]
    assert recs[0]["group_id"] is None and recs[0]["level"] == "ERROR"
    assert "自动驾驶启动失败" in recs[0]["message"]
    assert lg._groups == {}


def test_start_stopped_before_first_round_yields_zero_cards(tmp_path, monkeypatch):
    """首轮前主动停止：不提前开组，保持零轮卡（停止由控制器收尾记录）。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)

    class _Graph:
        def __init__(self, _ctx):
            pass

        def add_plugin(self, *_args):
            pass

        def load(self):
            return True

        def set_log_group(self, _gid):
            pass

    monkeypatch.setattr(imod, "NavGraph", _Graph)
    ctx = SimpleNamespace(connect=lambda: True, check_window_aspect=lambda: True,
                          lifecycle=SimpleNamespace(running=False,
                                                    sleep=lambda _s: True))
    m = imod.InfiniteDriveModule(ctx)
    assert m.start() is True
    assert _recs(lg) == []
    assert m._round_no == 0 and lg._groups == {}


# ---------- 轮卡边界：一轮一张，阶段只写进度 ----------

def test_each_round_group_closes_once(tmp_path, monkeypatch):
    """连刷两轮：每轮一开一合，首轮正文带模块初始化信息。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _flow_module(monkeypatch, round_total=2)
    assert m._run_flow(0) is True

    recs = _recs(lg)
    starts = [r for r in recs if r["event_type"] == "group_start"]
    assert [r["title"] for r in starts] == ["[极速狂飙] 第 1 轮", "[极速狂飙] 第 2 轮"]
    assert [r["fields"] for r in starts] == [
        {"module_name": "极速狂飙", "round_no": 1},
        {"module_name": "极速狂飙", "round_no": 2},
    ]
    assert [r["outcome"] for r in _round_ends(lg)] == ["success", "success"]
    assert lg._groups == {}
    _assert_all_paired(recs)

    first_logs = [r for r in recs
                  if r["event_type"] == "log" and r["group_id"] == starts[0]["group_id"]]
    first = first_logs[0]
    assert first["fields"] == {"layer": "detail"}
    assert "连刷 2 轮" in first["message"] and "全程直行" in first["message"]
    assert "录制" not in first["message"]
    assert all(not r["message"].startswith("[") for r in first_logs)
    last = first_logs[-1]
    assert last["fields"] == {"layer": "report"}
    assert "本轮结束" in last["message"] and "用时" not in last["message"]
    second_logs = [r for r in recs
                   if r["event_type"] == "log" and r["group_id"] == starts[1]["group_id"]]
    assert not any("开始" in r["message"] for r in second_logs)
    second_reports = [r for r in second_logs if r["fields"]["layer"] == "report"]
    assert any(r["message"] == "已完成设定的 2 轮" for r in second_reports)


class _PickGraph:
    """选卡页先命中；点槽后锚点持续消失（商店自关）。"""

    def __init__(self):
        self.clicked = False

    def run(self, entry, *_args, **_kwargs):
        if entry.startswith("infinite_drive.选卡.r"):
            self.clicked = True
            return True
        return False

    def probe(self, node, **_kwargs):
        from maaracing_master.core.nav_graph import ProbeOutcome

        if node == imod._CARD_ANCHOR:
            return ProbeOutcome.MISS if self.clicked else ProbeOutcome.HIT
        return ProbeOutcome.MISS


def test_pick_cards_logs_progress_in_round_group(tmp_path, monkeypatch):
    """选卡不再开 phase 组：只写一条进度行，归本轮卡。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    monkeypatch.setattr(imod, "STEP_POLL_S", 0.001)
    monkeypatch.setattr(imod, "PICK_CLOSE_WINDOW_S", 0.05)
    monkeypatch.setattr(imod, "PICK_CLOSE_QUIET_S", 0.0)
    m = _module()
    m.ctx = _FlowCtx()
    m._running = True
    m._graph = _PickGraph()
    monkeypatch.setattr(m, "_choose_card_slot", lambda: 0)

    m._open_grp("第 1 轮", "session")
    gid = m._log_grp.id
    assert m._pick_cards("card1") is True
    m._end_grp()

    recs = _recs(lg)
    _assert_all_paired(recs)
    body = [r for r in recs if r["event_type"] == "log" and r["group_id"] == gid]
    assert any("选卡（第一阶段）" in r["message"] for r in body), body
    assert body[0]["fields"] == {"layer": "detail"}


def test_pick_cards_failure_marks_detail(tmp_path, monkeypatch):
    """选卡失败原因是 L3 细则：报告行仍是本轮 L2，不把诊断混进汇报。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _module()
    m.ctx = _FlowCtx()
    m._running = True
    m._graph = _AllOkGraph()
    monkeypatch.setattr(m, "_wait_card_anchor", lambda **_kwargs: False)

    m._open_grp("第 1 轮", "session")
    assert m._pick_cards("card1") is False
    m._end_grp()

    warns = [r for r in _recs(lg)
             if r["event_type"] == "log" and r["level"] == "WARNING"]
    assert warns and warns[0]["fields"]["layer"] == "detail"


def test_drive_logs_progress_in_round_group(tmp_path, monkeypatch):
    """驾驶同样只写进度行：不新开 phase 组，仍归本轮卡。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _module()
    m.ctx = _FlowCtx()
    m._running = False                     # 直接跳过驾驶循环，只看开头的进度行
    m._graph = _AllOkGraph()

    m._open_grp("第 1 轮", "session")
    gid = m._log_grp.id
    assert m._drive("p1") is False
    m._end_grp()

    recs = _recs(lg)
    _assert_all_paired(recs)
    body = [r for r in recs if r["event_type"] == "log" and r["group_id"] == gid]
    assert any("驾驶（第一阶段" in r["message"] for r in body), body
    assert body[0]["fields"] == {"layer": "detail"}


# ---------- 轮尾显式终态 ----------

@pytest.mark.parametrize(("cleared", "level", "result"), [
    (True, 5, "通关"),
    (False, 1, "挑战失败"),
])
def test_round_terminal_success_for_confirmed_settlement(tmp_path, monkeypatch, cleared, level, result):
    """胜负已确认且执行正常：挑战失败也只记正文，轮卡仍 success。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _flow_module(monkeypatch, round_total=1)

    m._graph = _ModeGraph()
    m.last_settlement = {"record": {"level": level, "level_total": 5, "cleared": cleared}}
    assert m._run_flow(0) is True
    end = _round_ends(lg)[0]
    assert end["outcome"] == "success" and end["has_warning"] is not cleared
    reports = [r for r in _recs(lg) if r["event_type"] == "log"
               and r["group_id"] == end["group_id"] and r["fields"]["layer"] == "report"]
    assert len(reports) == 2
    assert result in reports[0]["message"] and reports[0]["fields"] == {"layer": "report"}
    assert reports[1]["message"] == "已完成设定的 1 轮"
    assert reports[-1]["seq"] < end["seq"]


def test_round_terminal_warning_when_settlement_unconfirmed(tmp_path, monkeypatch):
    """结算到位但胜负面读不出、流程仍可继续：轮卡 warning。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _flow_module(monkeypatch, round_total=1)

    m._graph = _ModeGraph()
    m.last_settlement = {}
    assert m._run_flow(0) is True
    recs = _recs(lg)
    end = _round_ends(lg)[0]
    assert end["outcome"] == "warning" and end["has_warning"] is True
    reports = [r for r in recs if r["event_type"] == "log"
               and r["group_id"] == end["group_id"] and r["fields"]["layer"] == "report"]
    assert len(reports) == 2
    assert "胜负未识别" in reports[0]["message"] and reports[0]["fields"] == {"layer": "report"}
    assert reports[1]["message"] == "已完成设定的 1 轮"
    assert reports[-1]["seq"] < end["seq"]
    _assert_all_paired(recs)


def test_round_terminal_failure_when_resume_exhausted(tmp_path, monkeypatch):
    """恢复耗尽且流程中止：轮卡 failure，汇报行写明中止原因。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _flow_module(monkeypatch, round_total=1)
    m._resume_attempts = imod.RESUME_MAX
    monkeypatch.setattr(m, "_run_step", lambda node, stage: False)

    assert m._run_flow(0) is False
    recs = _recs(lg)
    end = _round_ends(lg)[0]
    assert end["outcome"] == "failure" and end["has_error"] is True
    reports = [r for r in recs if r["event_type"] == "log"
               and r["group_id"] == end["group_id"] and r["fields"]["layer"] == "report"]
    assert len(reports) == 1 and "未落地，本轮中止" in reports[0]["message"]
    _assert_all_paired(recs)


def test_second_round_stop_is_incomplete(tmp_path, monkeypatch):
    """首轮正常结束，第二轮在途停止：第二轮卡 incomplete，首轮结局保留。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _flow_module(monkeypatch, round_total=2)

    def _step(node, stage):
        if m._round_no == 2:
            m._running = False
            return False
        return True

    monkeypatch.setattr(m, "_run_step", _step)
    assert m._run_flow(0) is True
    assert m._round_no == 2
    assert [r["outcome"] for r in _round_ends(lg)] == ["success", "incomplete"]
    _assert_all_paired(_recs(lg))


def test_start_normal_run_does_not_double_end_round(tmp_path, monkeypatch):
    """正常模块结束：轮尾已显式收组，start 的 finally 只兜底、不再补一个 end。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)

    class _Graph(_AllOkGraph):
        def __init__(self, _ctx):
            pass

        def add_plugin(self, *_args):
            pass

        def load(self):
            return True

        def request_stop(self):
            pass

        def shutdown(self):
            return True

    monkeypatch.setattr(imod, "NavGraph", _Graph)
    ctx = SimpleNamespace(connect=lambda: True, check_window_aspect=lambda: True,
                          lifecycle=SimpleNamespace(running=True,
                                                    sleep=lambda _s: True))
    m = imod.InfiniteDriveModule(ctx)
    m._round_total = 1
    monkeypatch.setattr(m, "_pick_cards", lambda phase: True)
    monkeypatch.setattr(m, "_drive", lambda phase: True)
    monkeypatch.setattr(m, "_run_step", lambda node, stage: True)
    monkeypatch.setattr(m, "_read_settlement", lambda: None)
    monkeypatch.setattr(m, "_read_level", lambda: 1)

    assert m.start() is True
    ends = _round_ends(lg)
    assert len(ends) == 1 and ends[0]["outcome"] == "success"
    assert lg._groups == {}
    _assert_all_paired(_recs(lg))


def test_stop_between_rounds_leaves_only_finished_round(tmp_path, monkeypatch):
    """轮间停止：第一轮正常收口后不再开第二轮卡。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _flow_module(monkeypatch, round_total=2)

    def _step(node, stage):
        if stage == "放弃·确认":
            m._running = False
        return True

    monkeypatch.setattr(m, "_run_step", _step)
    assert m._run_flow(0) is True
    assert m._round_no == 1
    assert [r["outcome"] for r in _round_ends(lg)] == ["success"]
    _assert_all_paired(_recs(lg))
