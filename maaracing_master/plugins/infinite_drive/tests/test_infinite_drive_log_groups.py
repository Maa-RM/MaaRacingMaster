# -*- coding: utf-8 -*-
"""极速狂飙日志分组边界与终态验收。

结构：一张任务级 L1 卡（模块启动开、模块结束收）+ 每轮一个嵌在卡内的
L2 阶段块（轮尾一次性按显式终态收）。锁七件事：

1. _tlog 开组期间归当前轮次组，组终态按组内 ERROR/WARNING 自动推导；
2. logger 无 group()（测试桩）时 _open_grp / _open_task_grp 回退 legacy 单行；
3. 停止路径显式 incomplete 与组内错误并存；
4. 一轮一张 L2 块：首轮前失败无组 ERROR、首轮前停止零 L2 块、选卡与驾驶只写
   阶段进度，每个 group_start 恰有一个 group_end；
5. 轮尾显式终态：success / warning / failure / incomplete；
6. 任务级组 fields 恰为 module_name；轮次组 parent_group_id 指向任务级组号；
7. 任务级终态按整个任务聚合：failure > incomplete > warning > success，
   任务级组在模块结束时恰收一次；启动故障仍是无组 ERROR，L1 卡体不写停止句。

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


def _starts(recs):
    return [r for r in recs if r["event_type"] == "group_start"]


def _ends(recs):
    return [r for r in recs if r["event_type"] == "group_end"]


def _task_start(recs):
    """任务级 L1 开组记录：fields 不带 round_no 与 parent_group_id。"""
    return next(r for r in _starts(recs)
                if "round_no" not in (r["fields"] or {})
                and "parent_group_id" not in (r["fields"] or {}))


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


class _StartGraph(_AllOkGraph):
    """start() 全链路用桩图：装配与加载都成功，导航动作由方法桩接管。"""

    def __init__(self, _ctx=None):
        pass

    def add_plugin(self, *_args):
        pass

    def load(self):
        return True

    def request_stop(self):
        pass

    def shutdown(self):
        return True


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


def _start_module(monkeypatch, *, round_total: int = 1, lifecycle_running: bool = True):
    """装配一条走 start() 全链路的模块：图桩加载成功，流程步由方法桩接管。"""
    m = _module()
    m.ctx = SimpleNamespace(
        connect=lambda: True, check_window_aspect=lambda: True,
        lifecycle=SimpleNamespace(running=lifecycle_running, sleep=lambda _s: True))
    m._round_total = round_total
    monkeypatch.setattr(imod, "NavGraph", lambda _ctx: _StartGraph())
    monkeypatch.setattr(m, "_pick_cards", lambda phase: True)
    monkeypatch.setattr(m, "_drive", lambda phase: True)
    monkeypatch.setattr(m, "_run_step", lambda node, stage: True)
    monkeypatch.setattr(m, "_read_settlement", lambda: None)
    monkeypatch.setattr(m, "_read_level", lambda: 1)
    return m


def _round_ends(lg):
    return _ends(_recs(lg))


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
    assert recs[1]["fields"] == {"layer": "detail"}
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


# ---------- 任务级 L1 组结构 ----------

def test_task_group_fields_carry_module_name_only(tmp_path, monkeypatch):
    """任务级组 fields 恰为 module_name：不带 round_no、不带 parent_group_id。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _module()
    m._open_task_grp()
    start = _starts(_recs(lg))[0]
    assert start["fields"] == {"module_name": "极速狂飙"}
    assert start["kind"] == "session"
    m._end_task_grp("success")
    _assert_all_paired(_recs(lg))


def test_round_group_carries_parent_group_id(tmp_path, monkeypatch):
    """轮次组 fields 带任务级组号；任务级句柄不被轮次收组带走。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _module()
    m._open_task_grp()
    task_gid = m._task_grp.id
    m._open_grp("[极速狂飙] 第 1 轮", "session", round_no=1)
    round_start = _starts(_recs(lg))[-1]
    assert round_start["fields"] == {
        "module_name": "极速狂飙", "round_no": 1, "parent_group_id": task_gid}
    m._end_grp()
    # 轮次组收口后任务级组仍在场，导航图组号回落到 None。
    assert m._task_grp is not None
    assert task_gid in lg._groups
    m._end_task_grp("success")
    _assert_all_paired(_recs(lg))


def test_task_group_close_is_idempotent(tmp_path, monkeypatch):
    """任务级组重复收口不产生迟到 group_end。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _module()
    m._open_task_grp()
    m._end_task_grp("success")
    m._end_task_grp("incomplete")
    ends = _ends(_recs(lg))
    assert [r["outcome"] for r in ends] == ["success"]
    assert lg._groups == {}


# ---------- 首轮前的启动故障与停止 ----------

def test_start_graph_load_failure_logs_without_group(tmp_path, monkeypatch):
    """首轮前图加载失败：ERROR 仍无组落「其他日志」，任务级组以 failure 收口。"""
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
    starts, ends = _starts(recs), _ends(recs)
    assert len(starts) == 1 and len(ends) == 1
    task = starts[0]
    assert task["fields"] == {"module_name": "极速狂飙"}
    assert ends[0]["group_id"] == task["group_id"] and ends[0]["outcome"] == "failure"
    errors = [r for r in recs if r["event_type"] == "log" and r["level"] == "ERROR"]
    assert len(errors) == 1
    assert errors[0]["group_id"] is None and "资源加载失败" in errors[0]["message"]
    # L1 卡体不挂任何启动故障行。
    assert not [r for r in recs if r["group_id"] == task["group_id"]
                and r["event_type"] == "log"]
    assert m._log_grp is None and m._task_grp is None and lg._groups == {}


def test_start_lane_drive_failure_logs_without_group(tmp_path, monkeypatch):
    """首轮前自动驾驶启动失败：同样无组 ERROR，任务级组以 failure 收口。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)

    class _Graph:
        def __init__(self, _ctx):
            pass

        def add_plugin(self, *_args):
            pass

        def load(self):
            return True

        def run(self, *_args, **_kwargs):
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
    starts, ends = _starts(recs), _ends(recs)
    assert len(starts) == 1 and len(ends) == 1
    assert ends[0]["outcome"] == "failure"
    errors = [r for r in recs if r["event_type"] == "log" and r["level"] == "ERROR"]
    assert len(errors) == 1
    assert errors[0]["group_id"] is None and "自动驾驶启动失败" in errors[0]["message"]
    assert lg._groups == {}


def test_unexpected_exception_marks_task_failure(tmp_path, monkeypatch):
    """未预期异常逃出流程：任务级组按 failure 收口，异常原样上抛（不吞）。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _start_module(monkeypatch, round_total=1)

    def _boom(_index):
        raise RuntimeError("流程炸了")

    monkeypatch.setattr(m, "_run_flow", _boom)
    with pytest.raises(RuntimeError, match="流程炸了"):
        m.start()
    recs = _recs(lg)
    starts, ends = _starts(recs), _ends(recs)
    assert len(starts) == 1 and len(ends) == 1
    assert ends[0]["group_id"] == starts[0]["group_id"]
    assert ends[0]["outcome"] == "failure"
    assert m._task_grp is None and m._log_grp is None and lg._groups == {}


def test_recording_cleanup_exception_closes_task_as_failure(tmp_path, monkeypatch):
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _start_module(monkeypatch, round_total=1)
    m.set_module_config({"drive_mode": "depth", "record_mode": True})

    def _stop_recording(_reason):
        raise RuntimeError("录制收尾异常")

    monkeypatch.setattr(m, "_begin_recording",
                        lambda: setattr(m, "_recorder", SimpleNamespace(stop=_stop_recording)))
    with pytest.raises(RuntimeError, match="录制收尾异常"):
        m.start()

    recs = _recs(lg)
    _assert_all_paired(recs)
    round_end, task_end = _ends(recs)
    assert round_end["outcome"] == "success"
    assert task_end["group_id"] == _task_start(recs)["group_id"]
    assert task_end["outcome"] == "failure"
    assert m._task_grp is None and lg._groups == {}


def test_start_stopped_before_first_round_yields_zero_round_blocks(tmp_path, monkeypatch):
    """首轮前主动停止：不开 L2 块；任务级组以 incomplete 收口，卡体不写停止句。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)

    class _Graph:
        def __init__(self, _ctx):
            pass

        def add_plugin(self, *_args):
            pass

        def load(self):
            return True

        def run(self, *_args, **_kwargs):
            return True

        def set_log_group(self, _gid):
            pass

    monkeypatch.setattr(imod, "NavGraph", _Graph)
    ctx = SimpleNamespace(connect=lambda: True, check_window_aspect=lambda: True,
                          lifecycle=SimpleNamespace(running=False,
                                                    sleep=lambda _s: True))
    m = imod.InfiniteDriveModule(ctx)
    assert m.start() is True
    recs = _recs(lg)
    starts, ends = _starts(recs), _ends(recs)
    assert len(starts) == 1 and len(ends) == 1
    assert ends[0]["outcome"] == "incomplete"
    # 无轮次组、无卡体日志；停止由控制器「运行收尾」记录。
    assert not [r for r in recs if r["event_type"] == "log"]
    assert m._round_no == 0 and lg._groups == {}


# ---------- 轮卡边界：一轮一张，阶段只写进度 ----------

def test_each_round_group_closes_once(tmp_path, monkeypatch):
    """连刷两轮：每轮一开一合，首轮正文带模块初始化信息。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _flow_module(monkeypatch, round_total=2)
    assert m._run_flow(0) is True

    recs = _recs(lg)
    starts = _starts(recs)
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


# ---------- 任务级终态聚合（start() 全链路） ----------

def test_normal_run_task_group_success(tmp_path, monkeypatch):
    """正常跑完：轮卡 success，任务级组恰收一次且 success；不补迟到 end。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _start_module(monkeypatch, round_total=1)

    assert m.start() is True
    recs = _recs(lg)
    starts, ends = _starts(recs), _ends(recs)
    assert len(starts) == 2 and len(ends) == 2
    task = _task_start(recs)
    task_end = next(r for r in ends if r["group_id"] == task["group_id"])
    round_end = next(r for r in ends if r["group_id"] != task["group_id"])
    assert task_end["outcome"] == "success"
    assert round_end["outcome"] == "success"
    assert task["fields"] == {"module_name": "极速狂飙"}
    round_start = next(r for r in starts if r["group_id"] != task["group_id"])
    assert round_start["fields"]["parent_group_id"] == task["group_id"]
    assert lg._groups == {}
    _assert_all_paired(recs)


def test_round_failure_marks_task_failure(tmp_path, monkeypatch):
    """任一轮以 failure 收：任务级组终态 failure。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _start_module(monkeypatch, round_total=1)
    m._resume_attempts = imod.RESUME_MAX
    monkeypatch.setattr(m, "_run_step", lambda node, stage: False)

    assert m.start() is False
    recs = _recs(lg)
    task = _task_start(recs)
    task_end = next(r for r in _ends(recs) if r["group_id"] == task["group_id"])
    round_end = next(r for r in _ends(recs) if r["group_id"] != task["group_id"])
    assert round_end["outcome"] == "failure"
    assert task_end["outcome"] == "failure"
    assert lg._groups == {}


def test_round_warning_marks_task_warning(tmp_path, monkeypatch):
    """轮次以 warning 收（胜负面未识别）：任务级组终态 warning。"""
    lg = Logger(tmp_path)
    monkeypatch.setattr(imod, "logger", lg)
    m = _start_module(monkeypatch, round_total=1)

    class _ModeStartGraph(_StartGraph):
        def probe(self, node, **_kwargs):
            return ProbeOutcome.HIT if node == imod._MODE_ANCHOR else ProbeOutcome.MISS

    monkeypatch.setattr(imod, "NavGraph", lambda _ctx: _ModeStartGraph())
    m.last_settlement = {}

    assert m.start() is True
    recs = _recs(lg)
    task = _task_start(recs)
    task_end = next(r for r in _ends(recs) if r["group_id"] == task["group_id"])
    round_end = next(r for r in _ends(recs) if r["group_id"] != task["group_id"])
    assert round_end["outcome"] == "warning"
    assert task_end["outcome"] == "warning"
    assert lg._groups == {}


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
