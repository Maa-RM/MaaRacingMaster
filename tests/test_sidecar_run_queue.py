# -*- coding: utf-8 -*-
"""运行队列执行语义的回归锁：顺序执行、失败/手动停止中止整轮、断点消费即清、退出条件。

判定表（每一项结束后）：
  - 抛异常 / natural=False → 该项 fail，中止整轮；
  - manual_stop=True → 该项 stopped，中止整轮（用户停止）；
  - 内置步骤 needs_update（发现更新且未开自动更新）→ 该项 stopped，中止整轮；
    轮次结局报 needs_action（非用户点击的收停要提示）；
  - 内置步骤请求退出本程序 → 该项 ok，剩余项 skip；
  - 自然跑完（含模块到限自动停止）→ ok，继续下一个。
  中止时剩余项标 skip。轮次开始/结束事件在 worker 线程内发出；auto_exit 只在
  整轮全部自然完成且步骤请求退出时发出。

注意不能在启动下一个模块之后才查停止信号——start_module 会清 stop_event（★ 唯一
clear 位置），事后查永远看不到上一轮的停止；实现必须在循环里、调用之前依据上一轮
结局判据决定去留。本文件用假 controller 把四种结局逐个钉住。

本文件导入 core.sidecar（经 controller 拉 maa 等重依赖），缺依赖时整文件 SKIP。
"""
from __future__ import annotations

import threading
import time
import types

import pytest

try:
    from maaracing_master.core import sidecar as sc
    from maaracing_master.core.sidecar import SidecarService
    _OK, _ERR = True, ""
except Exception as exc:  # noqa: BLE001
    _OK, _ERR = False, str(exc)

pytestmark = pytest.mark.skipif(
    not _OK, reason=f"运行队列执行语义测试需要完整运行时依赖：{_ERR}"
)


class _FakeController:
    """按脚本回放各模块结局：outcomes[mid] ∈ 'ok' | 'raise' | 'swallowed' | 'stopped'。"""

    def __init__(self, outcomes):
        self.outcomes = outcomes
        self.calls: list[tuple[str, object]] = []
        self.builtin_calls: list[tuple[str, object]] = []
        self.exit_requested = False
        self.last_run_natural = False
        self.last_step_outcome = None
        self._manual_stop = False

    def clear_run_requests(self):
        self._manual_stop = False  # 对齐真实现：受理新一轮时在 start 锁内复位

    def start_module(self, module_id, start_from=None, module_config=None):
        self.last_run_natural = False
        self.calls.append((module_id, start_from, module_config))
        outcome = self.outcomes.get(module_id, "ok")
        if outcome == "raise":
            raise RuntimeError("boom")
        if outcome == "swallowed":
            self.last_run_natural = False  # start_module 内部吞掉模块异常的路径
            return
        if outcome == "stopped":
            self._manual_stop = True  # 模块运行期间用户按下了停止（stop() 置位）
        self.last_run_natural = True

    def run_builtin_step(self, step_id, step_config=None):
        """内置步骤：按脚本回放 ok / raise / swallowed / exit / needs_update 结局。"""
        self.builtin_calls.append((step_id, step_config))
        self.last_run_natural = False
        outcome = self.outcomes.get(step_id, "ok")
        if outcome == "raise":
            raise RuntimeError("boom")
        if outcome == "swallowed":
            return False
        if outcome == "stopped":
            self._manual_stop = True   # 步骤执行期间用户按下了停止
            return False
        if outcome == "needs_update":
            # 步骤按判据主动收停（发现更新且未开自动更新）：run 返回 False、
            # natural 不成立，靠 last_step_outcome 与失败区分开
            self.last_step_outcome = "needs_update"
            return False
        if outcome == "launcher_update":
            # 启动器自身过旧：同样是「等人工做一步」，但动作与文案不同
            self.last_step_outcome = "launcher_update"
            return False
        if outcome == "stalled":
            # 步骤按无进展判据收停（画面冻住且认不出）：与撞时限的失败要分开说
            self.last_step_outcome = "stalled"
            return False
        self.last_step_outcome = "skipped" if outcome == "skipped" else "completed"
        self.last_run_natural = True
        if outcome == "exit":
            self.exit_requested = True  # 「关闭游戏」步骤里勾了「关闭后退出本程序」
        return True

    @property
    def manual_stop_requested(self):
        return self._manual_stop

    def stop(self):
        self._manual_stop = True


def _svc(controller):
    svc = object.__new__(SidecarService)
    svc._lock = threading.RLock()
    svc._controller = controller
    svc._worker = None
    svc._queue_run = None
    svc._round_result = None
    sent = []
    svc.send = sent.append
    return svc, sent


def _spawn(svc, plan):
    """起 worker 并返回线程引用——worker 结束时会把自己的槽位清成 None，
    断言必须持有线程对象本身，不能回头读 svc._worker。"""
    t = threading.Thread(target=svc._worker_main, args=(plan,), daemon=True)
    svc._worker = t
    t.start()
    return t


def _wait(thread):
    thread.join(timeout=5)
    assert not thread.is_alive()


def _event_names(sent):
    return [m.get("event") for m in sent]


def test_round_runs_enabled_order_and_finishes_naturally():
    """全部自然完成：按序执行、断点与配置按模块传入、结局全 ok、事件顺序固定。"""
    controller = _FakeController({"close_game": "exit"})
    svc, sent = _svc(controller)
    t = _spawn(svc, [
        {"kind": "module", "id": "a", "start_from": None, "config": None},
        {"kind": "module", "id": "b", "start_from": "b-stage", "config": {"k": 1}},
        {"kind": "builtin", "id": "close_game", "start_from": None, "config": {"exit_app": True}},
    ])
    _wait(t)
    assert [c[0] for c in controller.calls] == ["a", "b"]          # 按计划顺序
    assert controller.calls[1][1] == "b-stage"                     # 断点传入
    assert controller.calls[1][2] == {"k": 1}                      # 配置按模块注入
    assert controller.builtin_calls == [("close_game", {"exit_app": True})]
    assert svc._round_result == {"a": "ok", "b": "ok", "close_game": "ok"}
    assert svc._queue_run is None
    assert _event_names(sent) == ["round_started", "round_ended", "auto_exit"]
    ended = sent[1]["data"]
    assert ended["outcome"] == "completed"
    assert ended["step"] is None
    assert ended["title"] and ended["body"]


def test_round_events_carry_run_identity_and_clocks():
    """轮次事件带运行编号与双时钟：壳侧通知/任务栏能落到同一条时间轴。"""
    controller = _FakeController({})
    svc, sent = _svc(controller)
    t = threading.Thread(
        target=svc._worker_main,
        args=([{"kind": "builtin", "id": "launch", "start_from": None, "config": None}],
              "20261105_120000_r1"),
        daemon=True)
    svc._worker = t
    t.start()
    _wait(t)
    started, ended = sent[0]["data"], sent[1]["data"]
    assert started["run_id"] == ended["run_id"] == "20261105_120000_r1"
    for d in (started, ended):
        assert isinstance(d["ts_wall_ns"], int) and d["ts_wall_ns"] > 0
        assert isinstance(d["ts_mono_ns"], int) and d["ts_mono_ns"] > 0


def test_queue_run_carries_run_item_name():
    """运行实况带运行项显示名：状态行在「没有阶段」时显示它（内置步骤没有阶段）。

    名字取注册表里的 NAME，查不到回落 id——不能是空串，否则界面会掉进
    「停止中...」，那正是「有活干却取不到标签」的误导分支。
    """
    controller = _FakeController({})
    svc, sent = _svc(controller)
    seen = []
    orig_step, orig_module = controller.run_builtin_step, controller.start_module

    def spy_step(step_id, step_config=None):
        seen.append(dict(svc._queue_run))
        return orig_step(step_id, step_config)

    def spy_module(module_id, start_from=None, module_config=None):
        seen.append(dict(svc._queue_run))
        return orig_module(module_id, start_from, module_config)

    controller.run_builtin_step = spy_step
    controller.start_module = spy_module
    t = _spawn(svc, [
        {"kind": "builtin", "id": "launch_game", "start_from": None, "config": None},
        {"kind": "module", "id": "nope", "start_from": None, "config": None},
    ])
    _wait(t)
    assert seen == [
        {"index": 0, "total": 2, "current_module": "launch_game", "current_name": "启动游戏"},
        {"index": 1, "total": 2, "current_module": "nope", "current_name": "nope"},
    ]


def test_exception_aborts_round_and_marks_rest_skip():
    """模块抛异常 → 该模块 fail、剩余 skip、只有结束事件、不发 auto_exit。"""
    controller = _FakeController({"a": "raise"})
    svc, sent = _svc(controller)
    t = _spawn(svc, [
        {"kind": "module", "id": "a", "start_from": None, "config": None},
        {"kind": "module", "id": "b", "start_from": None, "config": None},
    ])
    _wait(t)
    assert [c[0] for c in controller.calls] == ["a"]               # b 不再启动
    assert svc._round_result == {"a": "fail", "b": "skip"}
    assert _event_names(sent) == ["round_started", "round_ended"]
    ended = sent[1]["data"]
    assert ended["outcome"] == "failed"
    assert ended["step"] == "a"
    assert "失败" in ended["title"]


def test_swallowed_failure_aborts_round():
    """start_module 吞掉的模块异常（natural=False）同样 fail + 中止。"""
    controller = _FakeController({"a": "swallowed"})
    svc, sent = _svc(controller)
    t = _spawn(svc, [
        {"kind": "module", "id": "a", "start_from": None, "config": None},
        {"kind": "module", "id": "b", "start_from": None, "config": None},
    ])
    _wait(t)
    assert svc._round_result == {"a": "fail", "b": "skip"}
    assert _event_names(sent) == ["round_started", "round_ended"]
    assert sent[1]["data"]["outcome"] == "failed"


def test_manual_stop_aborts_round_and_skips_auto_exit():
    """用户停止 → 当前模块 stopped、剩余 skip、轮次结束事件为 stopped、不触发 auto_exit。"""
    controller = _FakeController({"a": "stopped"})
    svc, sent = _svc(controller)
    t = _spawn(svc, [
        {"kind": "module", "id": "a", "start_from": None, "config": None},
        {"kind": "module", "id": "b", "start_from": None, "config": None},
    ])
    _wait(t)
    assert svc._round_result == {"a": "stopped", "b": "skip"}
    assert _event_names(sent) == ["round_started", "round_ended"]
    ended = sent[1]["data"]
    assert ended["outcome"] == "stopped"
    assert ended["step"] == "a"


def test_step_manual_stop_reports_stopped_not_fail():
    """步骤被手动停止时记「已停止」而不是「失败」：停止先于自然完成判定。"""
    controller = _FakeController({"launch_game": "stopped"})
    svc, sent = _svc(controller)
    t = _spawn(svc, [
        {"kind": "builtin", "id": "launch_game", "start_from": None, "config": None},
        {"kind": "module", "id": "a", "start_from": None, "config": None},
    ])
    _wait(t)
    assert svc._round_result == {"launch_game": "stopped", "a": "skip"}
    assert _event_names(sent) == ["round_started", "round_ended"]
    assert sent[1]["data"]["outcome"] == "stopped"
    assert sent[1]["data"]["step"] == "launch_game"
    assert "启动游戏" in sent[1]["data"]["body"]


def test_rejected_start_emits_no_round_events():
    """启动前校验拒绝：工作线程没起来，连轮次开始事件都不该有（不发通知的正向证据）。"""
    controller = _FakeController({})
    svc, sent = _svc(controller)
    svc._closed = False
    svc._queue_order = []
    svc._queue_enabled = {}
    svc._start_from = {}
    svc._module_config_cache = {}
    ok, _, err = svc.start({})
    assert not ok and "没有启用" in err
    assert sent == []
    assert svc._worker is None


def _patch_fake_module(monkeypatch):
    """让 start 能受理一个假模块（不改真实注册表）。"""
    monkeypatch.setattr(sc, "has_physical_controller", lambda: False)
    monkeypatch.setattr(sc, "check_required_assets", lambda mid: [])
    monkeypatch.setattr(
        sc, "get_module_info",
        lambda mid: {"id": mid, "name": mid, "stages": [], "expired": False},
    )
    cls = type("A", (), {
        "ID": "a",
        "required_capabilities": classmethod(lambda cls, cfg=None: frozenset()),
        "requires_exclusive_gamepad": classmethod(lambda cls, cfg=None: False),
    })
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {"a": cls})


class _FakePerfSampler:
    def __init__(self):
        self.calls = []

    def set_domain_reader(self, value):
        self.calls.append(("domain", value))

    def set_thread_labels(self, value):
        self.calls.append(("labels", value))


@pytest.mark.parametrize("write_error", [
    ValueError("I/O operation on closed file"),   # 输出流已关
    BrokenPipeError("pipe closed"),               # 壳正在关
    OSError("backend exited"),                    # 后端已退出
])
def test_event_write_failure_does_not_break_round(monkeypatch, write_error):
    """断管时事件写出失败只吞这一句：结局、采样器注销、线程槽归零照常完成。"""
    _patch_fake_module(monkeypatch)
    controller = _FakeController({})
    svc, _ = _svc(controller)
    svc._closed = False
    svc._queue_order = ["a"]
    svc._queue_enabled = {"a": True}
    svc._start_from = {}
    svc._module_config_cache = {}
    perf = _FakePerfSampler()
    monkeypatch.setattr(sc, "perf_sampler", perf)

    def broken_send(_obj):
        raise write_error

    svc.send = broken_send
    t = _spawn(svc, [{"kind": "module", "id": "a", "start_from": None, "config": None}])
    _wait(t)
    assert svc._round_result == {"a": "ok"}
    assert svc._queue_run is None
    assert svc._worker is None
    assert ("domain", None) in perf.calls
    assert ("labels", None) in perf.calls

    # 线程槽已归零：下一轮不会被「已在运行」拒绝
    ok, _, err = svc.start({})
    assert ok and err is None, err
    t2 = svc._worker
    if t2 is not None:
        _wait(t2)
    assert svc._round_result == {"a": "ok"}


def test_event_best_effort_does_not_swallow_cleanup_failure(monkeypatch):
    """保护范围只包住写：采样器注销失败必须照常抛出，不能被尽力发送吞掉。"""
    controller = _FakeController({})
    svc, _ = _svc(controller)

    class _FailingUnregister:
        def set_domain_reader(self, value):
            if value is None:
                raise RuntimeError("sampler unregister failed")

        def set_thread_labels(self, value):
            pass

    monkeypatch.setattr(sc, "perf_sampler", _FailingUnregister())
    with pytest.raises(RuntimeError, match="sampler unregister failed"):
        svc._worker_main([{"kind": "module", "id": "a", "start_from": None, "config": None}])


def test_step_needs_update_stops_round_and_notifies():
    """发现更新且未开自动更新：队列记「已停止」不记「失败」，但轮次结局是
    needs_action——用户可能早忘了自己关过更新开关，这类非点击收停必须提示。"""
    controller = _FakeController({"launch_game": "needs_update"})
    svc, sent = _svc(controller)
    t = _spawn(svc, [
        {"kind": "builtin", "id": "launch_game", "start_from": None, "config": None},
        {"kind": "module", "id": "a", "start_from": None, "config": None},
    ])
    _wait(t)
    assert svc._round_result == {"launch_game": "stopped", "a": "skip"}
    assert _event_names(sent) == ["round_started", "round_ended"]
    assert sent[1]["data"]["outcome"] == "needs_action"
    assert sent[1]["data"]["step"] == "launch_game"
    assert "更新" in sent[1]["data"]["title"]
    assert "启动游戏" in sent[1]["data"]["body"]


def test_step_launcher_update_notifies_launcher_action():
    """启动器自身过旧：同样是「不点停止的收停」，但提示必须指向启动器自己的更新按钮。

    与「游戏需要更新」共用一条笼统文案，玩家会去等补丁下载——那条路永远不会走完。
    """
    controller = _FakeController({"launch_game": "launcher_update"})
    svc, sent = _svc(controller)
    t = _spawn(svc, [
        {"kind": "builtin", "id": "launch_game", "start_from": None, "config": None},
        {"kind": "module", "id": "a", "start_from": None, "config": None},
    ])
    _wait(t)
    assert svc._round_result == {"launch_game": "stopped", "a": "skip"}
    assert sent[1]["data"]["outcome"] == "needs_action"
    assert "启动器" in sent[1]["data"]["title"]
    assert "启动器更新" in sent[1]["data"]["body"]
    assert "更新完成后重新运行" not in sent[1]["data"]["body"]  # 游戏补丁那套文案不串场


def test_step_stalled_is_reported_as_no_progress_not_generic_failure():
    """无进展判死：队列仍是失败，但通知要让玩家看出「冻住了」而不是「跑失败了」。

    笼统一条「运行失败」会把人引向重跑；而这条的真实原因往往是停在未识别的
    弹窗或客户端假死，重跑一次大概率还是红。
    """
    controller = _FakeController({"launch_game": "stalled"})
    svc, sent = _svc(controller)
    t = _spawn(svc, [
        {"kind": "builtin", "id": "launch_game", "start_from": None, "config": None},
        {"kind": "module", "id": "a", "start_from": None, "config": None},
    ])
    _wait(t)
    assert svc._round_result == {"launch_game": "fail", "a": "skip"}
    assert sent[1]["data"]["outcome"] == "failed"
    assert "没有进展" in sent[1]["data"]["title"]
    assert "画面" in sent[1]["data"]["body"]
    assert "执行失败" not in sent[1]["data"]["body"]


def test_step_skipped_continues_round_and_is_not_reported_ok():
    """步骤按模式主动跳过（仅显示意图）：记「已跳过」而不是「完成」，整轮继续。"""
    controller = _FakeController({"launch_game": "skipped"})
    svc, sent = _svc(controller)
    t = _spawn(svc, [
        {"kind": "builtin", "id": "launch_game", "start_from": None, "config": None},
        {"kind": "module", "id": "a", "start_from": None, "config": None},
    ])
    _wait(t)
    assert svc._round_result == {"launch_game": "skipped", "a": "ok"}
    assert controller.calls == [("a", None, None)]   # 跳过后仍继续下一项
    assert not any(m.get("event") == "auto_exit" for m in sent)


def test_set_run_queue_rejects_when_worker_starts_mid_validation(monkeypatch):
    """检查与写入之间的间隙里 start 受理了 worker：写入时必须重新检查并拒绝。"""
    controller = _FakeController({})
    svc, _ = _svc(controller)
    svc._queue_order = ["a"]
    svc._queue_enabled = {"a": True}
    svc._start_from = {}
    monkeypatch.setattr(sc, "_save_profile", lambda snapshot: None)

    def spawn_mid_validation():
        svc._worker = object()   # 校验间隙另一请求受理了 start
        return ["a"]

    monkeypatch.setattr(sc, "_step_ids", spawn_mid_validation)
    ok, _, err = svc.set_run_queue({"order": ["a"], "enabled": {"a": False}})
    assert not ok and "运行中" in err
    assert svc._queue_enabled == {"a": True}, "拒绝后编排状态不得被写入"


def test_set_start_from_rejects_when_worker_starts_mid_validation(monkeypatch):
    controller = _FakeController({})
    svc, _ = _svc(controller)
    svc._queue_order = ["a"]
    svc._queue_enabled = {"a": True}
    svc._start_from = {}
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {"a": object()})

    def spawn_mid_validation(mid):
        svc._worker = object()
        return {"stages": ["s1"]}

    monkeypatch.setattr(sc, "get_module_info", spawn_mid_validation)
    ok, _, err = svc.set_start_from({"module_id": "a", "stage": "s1"})
    assert not ok and "运行中" in err
    assert svc._start_from == {}, "拒绝后断点表不得被写入"


def test_run_queue_save_serialized_with_update(monkeypatch):
    """落盘与内存更新同锁：前一笔写完前下一笔不得改内存（写盘顺序=更新顺序）。"""
    controller = _FakeController({})
    svc, _ = _svc(controller)
    svc._queue_order = ["a"]
    svc._queue_enabled = {"a": True}
    svc._start_from = {}
    monkeypatch.setattr(sc, "_step_ids", lambda: ["a"])
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def fake_save(partial):
        calls.append(partial)
        if len(calls) == 1:
            entered.set()
            assert release.wait(2.0)
        return True  # 落盘成功（失败路径由保存失败的用例覆盖）

    monkeypatch.setattr(sc, "_save_profile", fake_save)
    a = threading.Thread(
        target=svc.set_run_queue,
        args=({"order": ["a"], "enabled": {"a": True}},), daemon=True)
    a.start()
    assert entered.wait(2.0)
    b_done = threading.Event()

    def b():
        svc.set_run_queue({"order": ["a"], "enabled": {"a": False}})
        b_done.set()

    tb = threading.Thread(target=b, daemon=True)
    tb.start()
    time.sleep(0.1)
    serialized = not b_done.is_set()
    release.set()
    a.join(2.0)
    tb.join(2.0)
    assert serialized, "落盘期间下一笔更新必须被锁挡住（否则写盘顺序可与内存顺序相反）"
    assert svc._queue_enabled == {"a": False}


def test_module_config_save_serialized_with_update(monkeypatch):
    controller = _FakeController({})
    svc, _ = _svc(controller)
    svc._module_config_cache = {}
    svc._module_config_rev = {}
    monkeypatch.setattr(sc, "_step_ids", lambda: ["a"])
    monkeypatch.setattr(sc, "_normalize_module_config", lambda mid, cfg: cfg)
    monkeypatch.setattr(sc, "_module_config_defaults", lambda mid: {"k"})
    monkeypatch.setattr(svc, "_module_config_view", lambda mid: {})
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def fake_save(partial):
        calls.append(partial)
        if len(calls) == 1:
            entered.set()
            assert release.wait(2.0)

    monkeypatch.setattr(sc, "_save_profile", fake_save)
    a = threading.Thread(
        target=svc.set_module_config,
        args=({"module_id": "a", "config": {"k": 1}},), daemon=True)
    a.start()
    assert entered.wait(2.0)
    b_done = threading.Event()

    def b():
        svc.set_module_config({"module_id": "a", "config": {"k": 2}})
        b_done.set()

    tb = threading.Thread(target=b, daemon=True)
    tb.start()
    time.sleep(0.1)
    serialized = not b_done.is_set()
    release.set()
    a.join(2.0)
    tb.join(2.0)
    assert serialized, "落盘期间下一笔配置更新必须被锁挡住"
    assert svc._module_config_cache["a"] == {"k": 2}


def test_persist_debug_flag_serializes_read_modify_write(monkeypatch):
    """debug 段读改写同锁：前一笔完成前下一笔不得读旧值（防并发覆盖丢键）。"""
    svc = object.__new__(SidecarService)
    svc._lock = threading.RLock()
    store = {}
    entered = threading.Event()
    release = threading.Event()
    reads = []

    def fake_load():
        reads.append(1)
        if len(reads) == 1:
            entered.set()
            assert release.wait(2.0)
        return dict(store)

    def fake_save(partial):
        store.update(partial)

    monkeypatch.setattr(sc, "_load_profile", fake_load)
    monkeypatch.setattr(sc, "_save_profile", fake_save)
    a = threading.Thread(target=svc._persist_debug_flag, args=("k1", True), daemon=True)
    a.start()
    assert entered.wait(2.0)
    b_done = threading.Event()

    def b():
        svc._persist_debug_flag("k2", True)
        b_done.set()

    tb = threading.Thread(target=b, daemon=True)
    tb.start()
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline and not b_done.is_set():
        time.sleep(0.01)
    serialized = not b_done.is_set()
    release.set()
    a.join(2.0)
    tb.join(2.0)
    assert serialized, "读改写须同锁：前一笔完成前下一笔不得读取旧值"
    assert store["debug"] == {"k1": True, "k2": True}


def test_rejected_start_preserves_breakpoint(monkeypatch):
    """启动校验失败不得消耗断点：下次开始仍从断点跑。"""
    monkeypatch.setattr(sc, "has_physical_controller", lambda: False)
    monkeypatch.setattr(sc, "check_required_assets", lambda mid: ["resources/missing.bin"])
    monkeypatch.setattr(sc, "get_module_info",
                        lambda mid: {"id": mid, "name": mid, "stages": ["a-1"],
                                     "expired": False})
    cls = type("A", (), {
        "ID": "a",
        "required_capabilities": classmethod(lambda cls, cfg=None: frozenset()),
        "requires_exclusive_gamepad": classmethod(lambda cls, cfg=None: False),
    })
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {"a": cls})
    controller = _FakeController({})
    svc, _ = _svc(controller)
    svc._closed = False
    svc._queue_order = ["a"]
    svc._queue_enabled = {"a": True}
    svc._start_from = {"a": "a-1"}
    svc._module_config_cache = {}

    ok, _, err = svc.start({})
    assert not ok and "资源缺失" in err
    assert svc._start_from == {"a": "a-1"}, "被拒的启动不得吞掉断点"


def test_debug_option_runtime_and_persist_atomic(monkeypatch):
    """同一开关的运行时生效与落盘须同锁：另一请求不得插队致运行时态与落盘态背离。"""
    svc = object.__new__(SidecarService)
    svc._lock = threading.RLock()
    runtime = {}
    entered = threading.Event()
    release = threading.Event()
    calls = []

    class _Ctl:
        debug = types.SimpleNamespace(last_toggle_seq=0)

        def set_debug_mode(self, v):
            calls.append(v)
            runtime["debug_mode"] = v
            if len(calls) == 1:
                entered.set()
                assert release.wait(2.0)

    svc._controller = _Ctl()
    store = {}
    monkeypatch.setattr(sc, "_load_profile", lambda: dict(store))
    monkeypatch.setattr(sc, "_save_profile", lambda p: store.update(p))
    a = threading.Thread(target=svc.set_debug_mode, args=({"enabled": True},), daemon=True)
    a.start()
    assert entered.wait(2.0)
    b_done = threading.Event()

    def b():
        svc.set_debug_mode({"enabled": False})
        b_done.set()

    tb = threading.Thread(target=b, daemon=True)
    tb.start()
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline and not b_done.is_set():
        time.sleep(0.01)
    b_completed_while_a_blocked = b_done.is_set()
    release.set()
    a.join(2.0)
    tb.join(2.0)
    assert not b_completed_while_a_blocked, "同一开关运行时生效与落盘须同锁，另一请求不得插队"
    assert runtime["debug_mode"] == store["debug"]["debug_mode"], "运行时态与落盘态必须一致"


def test_start_consumes_breakpoints_and_builds_plan(monkeypatch):
    """start 按启用顺序组计划、断点消费即清；空实现模块让真线程立即跑完。"""
    monkeypatch.setattr(sc, "has_physical_controller", lambda: False)
    monkeypatch.setattr(sc, "check_required_assets", lambda mid: [])
    monkeypatch.setattr(sc, "get_module_info", lambda mid: {
        "id": mid, "name": mid, "stages": [f"{mid}-1", f"{mid}-2"], "expired": False,
    })
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {
        "a": type("A", (), {"ID": "a",
                            "required_capabilities": classmethod(lambda cls, cfg=None: frozenset()),
                            "requires_exclusive_gamepad": classmethod(lambda cls, cfg=None: False)}),
        "b": type("B", (), {"ID": "b",
                            "required_capabilities": classmethod(lambda cls, cfg=None: frozenset()),
                            "requires_exclusive_gamepad": classmethod(lambda cls, cfg=None: False)}),
    })

    def make_svc(order, enabled, start_from):
        svc = object.__new__(SidecarService)
        svc._lock = threading.RLock()
        svc._closed = False
        svc._worker = None
        svc._queue_order = order
        svc._queue_enabled = enabled
        svc._start_from = start_from
        svc._queue_run = None
        svc._round_result = None
        svc._module_config_cache = {"a": {"loops": 3}}
        controller = _FakeController({})  # outcomes 空 = 全部自然完成，真线程立即跑完
        svc._controller = controller
        sent = []
        svc.send = sent.append
        return svc, controller

    # ① 正常路径：计划 = 启用序 + 各自配置槽 + 断点；断点表被消费清空
    svc, controller = make_svc(["a", "b"], {"a": True, "b": True}, {"b": "b-2"})
    ok, _, err = svc.start({})
    assert ok and err is None, err
    assert svc._start_from == {}            # 消费即清（start 受理时即弹出）
    assert svc._round_result is None        # 新一轮清掉上一轮结局
    t = svc._worker
    _wait(t)
    assert controller.calls == [("a", None, {"loops": 3}), ("b", "b-2", None)]
    assert svc._round_result == {"a": "ok", "b": "ok"}

    # ② 队列没有启用模块 → 拒绝
    svc2, _ = make_svc(["a"], {"a": False}, {})
    ok2, _, err2 = svc2.start({})
    assert not ok2 and "没有启用" in err2

    # ③ 断点不属于该模块阶段 → 整批拒绝（计划不成立）
    svc3, _ = make_svc(["a"], {"a": True}, {"a": "bad-stage"})
    ok3, _, err3 = svc3.start({})
    assert not ok3 and "不属于模块" in err3
