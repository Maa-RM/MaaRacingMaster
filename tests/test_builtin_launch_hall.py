# -*- coding: utf-8 -*-
"""启动步骤的路径与结局映射。

两条路径：
  正常运行            → 起进程、交窗口、跑启动链，按导航结局映射为 completed / stopped / failed
  仅显示意图          → 不执行大厅链路，skipped（没连、没认、没清弹窗，不能说"已完成"）
资源需求与业务结果分开判定，不互相推导。
"""
from __future__ import annotations

import threading
import time
import types
from pathlib import Path

import pytest

from maaracing_master.core import builtin_steps as bs

pytestmark = pytest.mark.usefixtures("no_ambient_game_window")


class _App:
    def __init__(self, intent: bool = False, mode: str = "gamepad"):
        self.intent_mode = intent
        self.click_mode = mode
        self.hwnd = 0
        self.adopted: list[int] = []

    def adopt_window(self, hwnd):
        self.adopted.append(hwnd)
        self.hwnd = hwnd

    def forget_window(self):
        self.hwnd = 0

    def request_exit(self):
        pass


class _FakeGraph:
    def __init__(self, run_ok: bool, outcome: str, sink: dict,
                 extended_deadline_s: float | None = None):
        self._run_ok = run_ok
        self.last_outcome = outcome
        self.last_extended_deadline_s = extended_deadline_s
        self._sink = sink

    def run(self, entry, reached=None, *, deadline_s=None,
            terminals=None, stall_s=None, extend_deadlines=None):
        self._sink["run_args"] = (entry, reached, deadline_s)
        self._sink["run_extra"] = {"terminals": terminals, "stall_s": stall_s}
        self._sink["extend_deadlines"] = extend_deadlines
        return self._run_ok


class _Session:
    def __init__(self, start_ok: bool = True, run_ok: bool = True,
                 outcome: str = "reached", outcomes=None,
                 extended_deadline_s: float | None = None):
        self.needs = frozenset({"game_link"})
        self.start_ok = start_ok
        # 重启衔接要跑第二张图：按调用序回放各自的结局
        self.outcomes = list(outcomes or [(run_ok, outcome)])
        self._extended_deadline_s = extended_deadline_s
        self.started = False
        self.relinked = 0
        self.graph_calls = 0
        self.seen: dict = {}

    def start(self):
        self.started = True
        return self.start_ok

    def relink(self):
        self.relinked += 1
        return True

    def graph(self, pipeline, image_dir):
        idx = min(self.graph_calls, len(self.outcomes) - 1)
        run_ok, outcome = self.outcomes[idx]
        self.graph_calls += 1
        self.seen["pipeline"] = Path(pipeline)
        self.seen["image"] = Path(image_dir)
        return _FakeGraph(run_ok, outcome, self.seen, self._extended_deadline_s)


@pytest.fixture()
def window_ready(monkeypatch):
    """窗口能正常拿到：不真的起进程，也不碰 Win32。"""
    monkeypatch.setattr(bs.game_process, "detect_game_exe",
                        lambda: Path("g112-Win64-Shipping.exe"))
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: False)
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: types.SimpleNamespace(pid=1))
    monkeypatch.setattr(bs.game_process, "wait_for_window",
                        lambda name, timeout, stop: 1234)


def _run(cfg=None, app=None, session=None, logs=None):
    logs = logs if logs is not None else []
    app = app or _App()
    session = session or _Session()
    stop = threading.Event()
    step = bs.LaunchGameStep(app)
    ok = step.run(dict(cfg or {}), stop, lambda m, lv="INFO": logs.append((lv, m)), session)
    return ok, step, session, logs


def test_running_game_is_adopted_not_relaunched(monkeypatch):
    """游戏已在运行时不拉第二个进程，直接接管现有窗口交给连接层。"""
    spawned: list = []
    monkeypatch.setattr(bs.game_process, "detect_game_exe",
                        lambda: Path("g112-Win64-Shipping.exe"))
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: True)
    monkeypatch.setattr(bs.game_process, "find_window_by_exe", lambda name: 5678)
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: spawned.append(exe) or types.SimpleNamespace(pid=1))
    app = _App()
    ok, step, _s, logs = _run({}, app=app, session=_Session())
    assert ok is True and step.last_outcome == "completed"
    assert spawned == []
    assert app.hwnd == 5678
    assert any("已在运行" in m for _lv, m in logs)


def test_running_game_without_window_waits_for_it(monkeypatch):
    """进程在但窗口还没出（刚双击完、还在加载）：等一轮再交给连接层。"""
    spawned: list = []
    monkeypatch.setattr(bs.game_process, "detect_game_exe",
                        lambda: Path("g112-Win64-Shipping.exe"))
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: True)
    monkeypatch.setattr(bs.game_process, "find_window_by_exe", lambda name: 0)
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: spawned.append(exe) or types.SimpleNamespace(pid=1))
    monkeypatch.setattr(bs.game_process, "wait_for_window",
                        lambda name, timeout, stop: 7777)
    app = _App()
    ok, step, _s, logs = _run({}, app=app, session=_Session())
    assert ok is True and step.last_outcome == "completed"
    assert app.hwnd == 7777 and spawned == []
    assert any("已在运行" in m for _lv, m in logs)


def test_running_game_without_window_never_fakes_completion(monkeypatch):
    """等到超时还是没有窗口 → 本步骤失败并说清真因，不能放行让下游报「链路建立失败」。"""
    monkeypatch.setattr(bs.game_process, "detect_game_exe",
                        lambda: Path("g112-Win64-Shipping.exe"))
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: True)
    monkeypatch.setattr(bs.game_process, "find_window_by_exe", lambda name: 0)
    monkeypatch.setattr(bs.game_process, "wait_for_window",
                        lambda name, timeout, stop: 0)
    app = _App()
    session = _Session()
    ok, step, _s, logs = _run({}, app=app, session=session)
    assert ok is False and step.last_outcome == "failed"
    assert app.hwnd == 0 and session.started is False
    assert any(lv == "ERROR" and "未等到游戏窗口" in m for lv, m in logs)


def test_running_game_without_known_install_path_enters_hall(monkeypatch):
    """安装路径探测不到、但游戏已在运行：仍要接管窗口进大厅，不能直接失败。"""
    monkeypatch.setattr(bs.game_process, "detect_game_exe", lambda: None)
    monkeypatch.setattr(bs.game_process, "find_window_by_process", lambda: 4321)
    app = _App()
    session = _Session()
    ok, step, _s, logs = _run({}, app=app, session=session)
    assert ok is True and step.last_outcome == "completed"
    assert app.hwnd == 4321 and session.graph_calls == 1
    assert any("已在运行" in m for _lv, m in logs)


def test_no_install_path_and_no_running_game_fails_with_reason(monkeypatch):
    """既没有安装路径、也没有在跑的游戏窗口：失败并说清真因。"""
    monkeypatch.setattr(bs.game_process, "detect_game_exe", lambda: None)
    app = _App()
    session = _Session()
    ok, step, _s, logs = _run({}, app=app, session=session)
    assert ok is False and step.last_outcome == "failed"
    assert app.hwnd == 0 and session.started is False
    assert any(lv == "ERROR" and "未能定位游戏主程序" in m for lv, m in logs)


def test_window_timeout_falls_back_to_launcher(monkeypatch):
    """等窗口超时改走官方启动器再等一轮，不在第一跳就判失败。"""
    launched: list = []
    monkeypatch.setattr(bs.game_process, "detect_game_exe",
                        lambda: Path("g112-Win64-Shipping.exe"))
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: False)
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: launched.append(exe.name) or types.SimpleNamespace(pid=1))
    monkeypatch.setattr(bs.game_process, "detect_launcher_exe", lambda: Path("Launcher.exe"))
    # 启动器要求管理员权限，回退走 spawn_launcher 的提权路径（裸 Popen 会 740）
    monkeypatch.setattr(bs.game_process, "spawn_launcher",
                        lambda exe: launched.append(exe.name) or 4321)
    remaining = [0, 4321]  # 第一轮超时，回退后第二轮拿到窗口
    monkeypatch.setattr(bs.game_process, "wait_for_window",
                        lambda name, timeout, stop: remaining.pop(0))
    ok, step, _s, logs = _run({})
    assert ok is True and step.last_outcome == "completed"
    assert launched == ["g112-Win64-Shipping.exe", "Launcher.exe"]
    assert any("改走官方启动器" in m for _lv, m in logs)


def test_window_timeout_fallback_keeps_running_launcher(monkeypatch):
    """启动器已在运行：回退不再拉第二份，提示在其中点开始并继续等窗口。"""
    launched: list = []
    monkeypatch.setattr(bs.game_process, "detect_game_exe",
                        lambda: Path("g112-Win64-Shipping.exe"))
    monkeypatch.setattr(bs.game_process, "game_running",
                        lambda name: name.lower() == "launcher.exe")
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: launched.append(exe.name) or types.SimpleNamespace(pid=1))
    monkeypatch.setattr(bs.game_process, "detect_launcher_exe", lambda: Path("Launcher.exe"))
    monkeypatch.setattr(bs.game_process, "spawn_launcher",
                        lambda exe: launched.append("launcher-spawned") or 4321)
    remaining = [0, 4321]  # 第一轮超时，第二轮拿到窗口
    monkeypatch.setattr(bs.game_process, "wait_for_window",
                        lambda name, timeout, stop: remaining.pop(0))
    ok, _step, _s, logs = _run({})
    assert ok is True
    assert launched == ["g112-Win64-Shipping.exe"]   # 没有再拉一份启动器
    assert any("已在运行" in m for _lv, m in logs)


def test_intent_mode_reports_skipped_not_completed(window_ready):
    """仅显示意图：不会确认，也就没验证大厅——结果必须是「跳过」。"""
    ok, step, session, logs = _run({}, app=_App(intent=True))
    assert ok is True
    assert step.last_outcome == "skipped"
    assert session.started is False and session.graph_calls == 0
    assert any(lv == "WARNING" and "跳过进入大厅" in m for lv, m in logs)


def test_normal_run_reaches_hall(window_ready):
    ok, step, session, logs = _run({"hall_timeout_s": 120})
    assert ok is True
    assert step.last_outcome == "completed"
    assert session.seen["run_args"] == (bs.STARTUP_ENTRY, bs.STARTUP_DONE, 120.0)
    assert any("已进入游戏大厅" in m for _lv, m in logs)


def test_deadline_maps_to_failed_with_actionable_log(window_ready):
    ok, step, _s, logs = _run({"hall_timeout_s": 90},
                              session=_Session(run_ok=False, outcome="deadline"))
    assert ok is False
    assert step.last_outcome == "failed"
    assert any(lv == "ERROR" and "未进入游戏大厅" in m for lv, m in logs)
    assert any("把本步骤移出任务列表" in m for _lv, m in logs)


def test_stopped_maps_to_warning_not_error(window_ready):
    ok, step, _s, logs = _run({}, session=_Session(run_ok=False, outcome="stopped"))
    assert ok is False
    assert step.last_outcome == "stopped"
    assert [lv for lv, m in logs if "未完成进入大厅" in m] == ["WARNING"]


def test_load_failure_points_at_resource_dir(window_ready):
    ok, step, _s, logs = _run({}, session=_Session(run_ok=False, outcome="load_failed"))
    assert ok is False
    assert step.last_outcome == "failed"
    assert any("core/resources/startup" in m for _lv, m in logs)


def test_session_start_failure_fails_without_running_graph(window_ready):
    ok, step, session, logs = _run({}, session=_Session(start_ok=False))
    assert ok is False
    assert step.last_outcome == "failed"
    assert session.graph_calls == 0
    assert any(lv == "ERROR" and "游戏链路建立失败" in m for lv, m in logs)


def test_required_resources_follow_click_mode():
    """资源需求只由运行模式决定，点击模式不再强绑虚拟手柄。"""
    assert bs.LaunchGameStep(_App(mode="bg_winpos")).required_resources({}) == frozenset(
        {"game_link", "wgc_capture"})
    assert bs.LaunchGameStep(_App(mode="real")).required_resources({}) == frozenset(
        {"game_link", "wgc_capture"})
    assert bs.LaunchGameStep(_App(intent=True)).required_resources({}) == frozenset()


class _ScriptedSession:
    """重启衔接专用：按调用序回放两张图的结局，并记录每次 run 的判据参数。"""

    needs = frozenset({"game_link"})

    def __init__(self, outcomes, extended_deadlines=None):
        self._outcomes = list(outcomes)
        self._extended = list(extended_deadlines or [])
        self.graph_calls = 0
        self.relinked = 0
        self.deadlines: list = []
        self.terminals: list = []
        self.extend_deadlines: list = []

    def start(self):
        return True

    def relink(self):
        self.relinked += 1
        return True

    def graph(self, pipeline, image_dir):
        idx = min(self.graph_calls, len(self._outcomes) - 1)
        ok, outcome = self._outcomes[idx]
        ext = self._extended[idx] if idx < len(self._extended) else None
        self.graph_calls += 1
        return _ScriptedGraph(ok, outcome, self, ext)


class _ScriptedGraph:
    def __init__(self, ok: bool, outcome: str, sink: _ScriptedSession,
                 extended_deadline_s: float | None = None):
        self._ok = ok
        self.last_outcome = outcome
        self.last_extended_deadline_s = extended_deadline_s
        self._sink = sink

    def run(self, entry, reached=None, *, deadline_s=None,
            terminals=None, stall_s=None, extend_deadlines=None):
        self._sink.deadlines.append(deadline_s)
        self._sink.terminals.append(terminals)
        self._sink.extend_deadlines.append(extend_deadlines)
        return self._ok


def test_patch_restart_is_handed_over_not_failed(monkeypatch):
    """补丁日「本次更新需要重启」：点掉后进程退出，是计划内一步，不是失败。

    判据：图按专用终点收（terminals 里带 restart_pending）、清掉失效句柄、
    重拉后重接链路再跑第二张图，最后照常进大厅。
    """
    windows = [1111, 2222]
    spawned: list = []
    monkeypatch.setattr(bs.game_process, "detect_game_exe",
                        lambda: Path("g112-Win64-Shipping.exe"))
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: False)
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: spawned.append(exe.name) or types.SimpleNamespace(pid=1))
    monkeypatch.setattr(bs.game_process, "wait_for_window",
                        lambda name, timeout, stop: windows.pop(0))
    app = _App()
    session = _ScriptedSession([(False, "restart_pending"), (True, "reached")])
    ok, step, _s, logs = _run({"hall_timeout_s": 300}, app=app, session=session)

    assert ok is True and step.last_outcome == "completed"
    assert session.graph_calls == 2 and session.relinked == 1
    assert session.terminals[0] == {bs.STARTUP_RESTART: "restart_pending"}
    assert session.deadlines[0] == 300.0
    # 第二程共用同一份预算，不是再给一份。剩余预算 = 绝对截止时间 - 当前时刻，
    # 两个浮点数相减在边界上会带出半个 ulp（实测 300.00000000000006），这里判的是
    # 「没有第二份 300s」，不是逐比特相等。
    assert session.deadlines[1] <= 300.0 + 1e-6
    assert spawned == ["g112-Win64-Shipping.exe", "g112-Win64-Shipping.exe"]
    assert app.adopted == [1111, 2222]          # 旧句柄丢掉，采纳重启后的新窗口
    assert any("按计划内重启衔接" in m for _lv, m in logs)
    assert any("重启后已找到游戏窗口" in m for _lv, m in logs)


def test_patch_day_budget_covers_all_three_legs(monkeypatch):
    """闸门真装过补丁 → 大厅预算按补丁日放大：300s 只够首段（实测 265s）。"""
    monkeypatch.setattr(bs.game_process, "detect_game_exe",
                        lambda: Path("g112-Win64-Shipping.exe"))
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: False)
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: types.SimpleNamespace(pid=1))
    monkeypatch.setattr(bs.game_process, "wait_for_window",
                        lambda name, timeout, stop: 1234)
    monkeypatch.setattr(bs.LaunchGameStep, "_launcher_gate",
                        lambda self, cfg, exe, stop, log: "updated")
    session = _ScriptedSession([(True, "reached")])
    ok, step, _s, logs = _run({"hall_timeout_s": 300}, session=session)
    assert ok is True
    assert session.deadlines == [bs.LaunchGameStep._PATCH_DAY_BUDGET_S]
    assert any("补丁日" in m for _lv, m in logs)


def test_restart_relaunch_waits_within_same_budget(monkeypatch):
    """补丁日第二程的「等窗口」也吃同一份预算：剩余 5s 就不许按 300s 等。

    否则硬上限会被这一段悄悄突破，900s 只是纸面数字。
    """
    clock = [100.0]
    monkeypatch.setattr(bs.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: False)
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: types.SimpleNamespace(pid=1))
    waits: list = []

    def _wait(name, timeout, stop):
        waits.append(timeout)
        return 2222

    monkeypatch.setattr(bs.game_process, "wait_for_window", _wait)
    app = _App()
    step = bs.LaunchGameStep(app)
    session = _ScriptedSession([(True, "reached")])
    logs: list = []
    ok = step._restart_and_reenter(
        session, 300.0, None, lambda m, lv="INFO": logs.append((lv, m)),
        cfg={}, exe=Path("g112-Win64-Shipping.exe"), deadline_at=105.0)
    assert ok is True and step.last_outcome == "completed"
    assert waits == [5.0], "等窗口要按剩余预算截断，不能拿整段 300s"
    assert app.adopted == [2222] and session.relinked == 1


def test_relaunch_fallback_shares_one_deadline(monkeypatch):
    """剩 5s 时直启等 5s 就用完了：不许再拉启动器、也不许再等第二个 5s。"""
    clock = [100.0]
    monkeypatch.setattr(bs.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: types.SimpleNamespace(pid=1))
    waits: list = []

    def _wait(name, timeout, stop):
        waits.append(timeout)
        clock[0] += timeout   # 等满就用掉预算
        return 0

    monkeypatch.setattr(bs.game_process, "wait_for_window", _wait)
    spawned_launcher: list = []
    monkeypatch.setattr(bs.game_process, "detect_launcher_exe", lambda: Path("Launcher.exe"))
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: False)
    monkeypatch.setattr(bs.game_process, "spawn_launcher",
                        lambda exe: spawned_launcher.append(exe.name) or True)

    step = bs.LaunchGameStep(_App())
    hwnd = step._launch_and_wait({}, Path("g112-Win64-Shipping.exe"), 300, None,
                                 lambda m, lv="INFO": None, deadline_at=105.0)
    assert hwnd == 0
    assert waits == [5.0], "回退那一段没有预算了，不该再等"
    assert spawned_launcher == [], "预算用尽后不许再产生拉起动作"


def test_stop_signal_prevents_spawn(monkeypatch):
    """停止已置位：一个拉起动作都不许发生（重启衔接里这条最容易被漏掉）。"""
    spawned: list = []
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: spawned.append(exe.name) or types.SimpleNamespace(pid=1))
    stop = threading.Event()
    stop.set()
    step = bs.LaunchGameStep(_App())
    hwnd = step._launch_and_wait({}, Path("g112-Win64-Shipping.exe"), 5, stop,
                                 lambda m, lv="INFO": None)
    assert hwnd == 0 and spawned == []


def test_restart_before_relaunch_respects_budget_and_stop(monkeypatch):
    """衔接还没开始就超预算/被叫停：不拉起、不接续，直接按对应结局收。"""
    spawned: list = []
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: False)
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: spawned.append(1) or types.SimpleNamespace(pid=1))
    step = bs.LaunchGameStep(_App())
    session = _ScriptedSession([(True, "reached")])
    log = lambda m, lv="INFO": None  # noqa: E731

    ok = step._restart_and_reenter(session, 300.0, None, log, cfg={},
                                   exe=Path("g112-Win64-Shipping.exe"),
                                   deadline_at=time.monotonic() - 1.0)
    assert ok is False and step.last_outcome == "failed"
    assert spawned == [], "预算已过，不许再拉起"

    stop = threading.Event()
    stop.set()
    ok = step._restart_and_reenter(session, 300.0, stop, log, cfg={},
                                   exe=Path("g112-Win64-Shipping.exe"),
                                   deadline_at=time.monotonic() + 30.0)
    assert ok is False and step.last_outcome == "stopped"
    assert spawned == []


def test_second_restart_request_is_refused(monkeypatch):
    """只接一次重启：第二次弹重启提示说明客户端状态不对，交人工，不无限接力。"""
    monkeypatch.setattr(bs.game_process, "detect_game_exe",
                        lambda: Path("g112-Win64-Shipping.exe"))
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: False)
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: types.SimpleNamespace(pid=1))
    monkeypatch.setattr(bs.game_process, "wait_for_window",
                        lambda name, timeout, stop: 1234)
    session = _ScriptedSession([(False, "restart_pending"), (False, "restart_pending")])
    ok, step, _s, logs = _run({"hall_timeout_s": 300}, session=session)
    assert ok is False and step.last_outcome == "failed"
    assert session.graph_calls == 2
    assert any(lv == "ERROR" and "再次要求重启" in m for lv, m in logs)


def test_window_closed_midway_is_its_own_outcome(window_ready):
    """进程中途消失但不是重启终点：意外关闭，与「重启」分开报。"""
    ok, step, _s, logs = _run({}, session=_Session(run_ok=False, outcome="task_failed"))
    assert ok is False and step.last_outcome == "window_closed"
    assert any(lv == "ERROR" and "不是更新后的计划内重启" in m for lv, m in logs)


def test_stalled_is_reported_as_no_progress_not_timeout(window_ready):
    """无进展判死：日志要能说清「画面冻住且认不出」，不是「时限不够」。"""
    ok, step, _s, logs = _run({}, session=_Session(run_ok=False, outcome="stalled"))
    assert ok is False and step.last_outcome == "stalled"
    assert any(lv == "ERROR" and "无变化" in m for lv, m in logs)


def test_hall_run_uses_stall_window_and_terminal_map(window_ready):
    """平常日也要声明无进展窗口与重启终点：判据写死在步骤里，不靠调用方临时拼。"""
    ok, step, session, _logs = _run({"hall_timeout_s": 120})
    assert ok is True
    assert session.seen["run_extra"] == {
        "terminals": {bs.STARTUP_RESTART: "restart_pending"},
        "stall_s": bs.LaunchGameStep._STALL_WINDOW_S,
    }
    assert session.seen["extend_deadlines"] == {
        bs.STARTUP_UPDATING: bs.LaunchGameStep._PATCH_TIMEOUT_S,
    }


def test_extended_updating_deadline_reports_effective_budget(window_ready):
    """命中更新等待节点后超时，日志必须报放宽后的预算而不是原 hall_timeout_s。"""
    session = _Session(
        run_ok=False,
        outcome="deadline",
        extended_deadline_s=bs.LaunchGameStep._PATCH_TIMEOUT_S,
    )
    ok, step, _s, logs = _run({"hall_timeout_s": 300}, session=session)
    assert ok is False and step.last_outcome == "failed"
    expected = f"{bs.LaunchGameStep._PATCH_TIMEOUT_S:.0f}s 内未进入游戏大厅"
    assert any(lv == "ERROR" and expected in m for lv, m in logs)


def test_extended_updating_deadline_carries_across_restart(monkeypatch):
    """首程因资源检查/合并放宽预算后若再触发重启，第二程沿用同一份放宽后的上限。"""
    clock = [100.0]
    monkeypatch.setattr(bs.time, "monotonic", lambda: clock[0])
    windows = [1111, 2222]
    monkeypatch.setattr(bs.game_process, "detect_game_exe",
                        lambda: Path("g112-Win64-Shipping.exe"))
    monkeypatch.setattr(bs.game_process, "game_running", lambda name: False)
    monkeypatch.setattr(bs.game_process, "spawn",
                        lambda exe, args: types.SimpleNamespace(pid=1))
    monkeypatch.setattr(bs.game_process, "wait_for_window",
                        lambda name, timeout, stop: windows.pop(0))

    ext = bs.LaunchGameStep._PATCH_TIMEOUT_S
    session = _ScriptedSession(
        [(False, "restart_pending"), (True, "reached")],
        extended_deadlines=[ext, None],
    )
    ok, step, _s, _logs = _run({"hall_timeout_s": 300}, session=session)
    assert ok is True and step.last_outcome == "completed"
    assert session.deadlines == [300.0, ext]
    assert session.extend_deadlines[0] == {bs.STARTUP_UPDATING: ext}
    assert session.extend_deadlines[1] is None


def test_hall_milestone_marks_report_layer_without_duplicate_duration(window_ready):
    """进大厅里程碑带 layer=report，且不重复卡头的用时。"""
    records: list[tuple[str, str, dict | None]] = []
    step = bs.LaunchGameStep(_App())
    ok = step.run(
        {"hall_timeout_s": 120},
        threading.Event(),
        lambda msg, level="INFO", *, fields=None: records.append((level, msg, fields)),
        _Session(),
    )
    assert ok is True
    reports = [(lv, msg, f) for lv, msg, f in records if f and f.get("layer") == "report"]
    assert reports == [("INFO", "已进入游戏大厅", {"layer": "report"})]
