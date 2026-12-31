# -*- coding: utf-8 -*-
"""fatal 通道与总时限。

协议事实：MaaFW 里「识别命中但动作失败」会进入该节点的 `on_error`，与「视觉没命中」
走同一条路。所以基础设施故障不能靠 on_error 传播——桥内记 fatal，由轮询循环与
run 收尾各查一次。这里锁三件事：

1. **job 成功后仍要复查 fatal**：动作桥可能在最后一刻记录故障，不能被成功状态覆盖；
2. 总时限到期先停框架再返回，结局是 deadline；
3. **只有「完全没有帧」才算基础设施故障**：WGC 对静止画面不出新帧（加载页/后台
   暂停），帧龄增长是正常状态，继续复用最后一帧等待。
"""
from __future__ import annotations

import math
import time
from unittest.mock import MagicMock

import pytest

try:
    from maaracing_master.core import nav_graph as ng

    _RUNTIME_OK, _RUNTIME_ERR = True, ""
except Exception as exc:  # noqa: BLE001
    _RUNTIME_OK, _RUNTIME_ERR = False, str(exc)

pytestmark = pytest.mark.skipif(
    not _RUNTIME_OK, reason=f"需要完整运行时依赖（maa/…）：{_RUNTIME_ERR}"
)


@pytest.fixture
def settled_maa(pure_maa, monkeypatch):
    # 故障传播测试只关心结束原因，收尾超时由独立用例覆盖。
    monkeypatch.setattr(ng, "_wait_job_settled", lambda job, timeout_s=None: True)


class _Ctx:
    def __init__(self, frame_age_ms: float = 5.0):
        self.capture = MagicMock()
        self.capture.frame_with_age.return_value = (object(), 1, 0.0, frame_age_ms)
        self.lifecycle = MagicMock()
        self.lifecycle.running = True
        self.click_mode = "real"


class _Job:
    def __init__(self, done: bool, succeeded: bool = True):
        self.status = MagicMock()
        self.status.done = done
        self.succeeded = succeeded

    @property
    def done(self):  # 真 TaskJob 同时暴露 .done 与 .status.done
        return self.status.done


def _graph(ctx: _Ctx, job: _Job) -> ng.NavGraph:
    g = ng.NavGraph(ctx)
    g._loaded = True  # 跳过真加载：本文件只测 run 的结局判定
    g._tasker = MagicMock()
    g._tasker.post_task.return_value = job
    g._tasker.get_latest_node.return_value = MagicMock(completed=True)
    return g


def test_fatal_recorded_during_run_wins_over_job_success(settled_maa):
    ctx = _Ctx()
    g = _graph(ctx, _Job(done=True, succeeded=True))
    g._tasker.post_task.side_effect = lambda entry: (g.report_fatal("截图链路挂了"), g._tasker.post_task.return_value)[1]

    assert g.run("startup.boot", reached="startup.done") is False
    assert g.last_outcome == "task_failed", "job 成功不得覆盖已记录的 fatal"


def test_fatal_from_missing_frame_terminates_run(settled_maa):
    ctx = _Ctx()
    ctx.capture.frame_with_age.return_value = (None, 0, 0, math.inf)
    g = _graph(ctx, _Job(done=False))

    assert g.run("startup.boot", deadline_s=2.0) is False
    assert g.last_outcome == "task_failed"


def test_stale_frame_is_not_fatal(settled_maa):
    """WGC 静止画面不出新帧：帧龄增长只告警、继续等，不判采集故障。"""
    ctx = _Ctx(frame_age_ms=ng.FRAME_STATIC_WARN_MS + 1000)
    g = _graph(ctx, _Job(done=False))

    assert g.run("startup.boot", deadline_s=0.8) is False
    assert g.last_outcome == "deadline"


def test_deadline_stops_framework_and_reports(settled_maa):
    g = _graph(_Ctx(), _Job(done=False))
    t0 = time.perf_counter()
    assert g.run("startup.boot", deadline_s=0.05) is False
    assert g.last_outcome == "deadline"
    assert time.perf_counter() - t0 < 1.5, "到期必须尽快返回，而不是等满收摊上限"
    g._tasker.post_stop.assert_called_once()


def test_reached_requires_terminal_node_completed(settled_maa):
    g = _graph(_Ctx(), _Job(done=True, succeeded=True))
    g._tasker.get_latest_node.return_value = MagicMock(completed=False)
    assert g.run("startup.boot", reached="startup.done") is False
    assert g.last_outcome == "task_failed"

    g2 = _graph(_Ctx(), _Job(done=True, succeeded=True))
    assert g2.run("startup.boot", reached="startup.done") is True
    assert g2.last_outcome == "reached"


def test_run_clears_tasker_cache_before_posting(settled_maa):
    """每一段跑图前清掉上一轮的 latest node，否则终点判定会拿到旧任务记录。

    2026-12-10 车队经理第二场：上一段 race_boot 完成过「一场完成」，下一段 boot
    在选对手页正常到达，却因残留记录被判成 leftover_finished，整轮空转重试。
    """
    g = _graph(_Ctx(), _Job(done=True, succeeded=True))
    order = []
    job = g._tasker.post_task.return_value
    g._tasker.clear_cache.side_effect = lambda: order.append("clear")
    g._tasker.post_task.side_effect = lambda entry: order.append("post") or job

    assert g.run("manager_daily.boot", reached="manager_daily.选对手就绪") is True
    assert order == ["clear", "post"], "必须先清缓存再投递任务"


def _node(completed: bool):
    return MagicMock(completed=completed)


def test_declared_terminal_wins_over_reached(settled_maa):
    """一条图可以有多个「正常结束」：计划内重启收在自己的终结点上。

    这条路径必须返回 False 并给出标签，否则调用方只会看到 job 成功、把它当到大厅。
    """
    g = _graph(_Ctx(), _Job(done=True, succeeded=True))
    g._tasker.get_latest_node.side_effect = lambda name: _node(True)
    assert g.run("startup.boot", reached="startup.done",
                 terminals={"startup.restart.end": "restart_pending"}) is False
    assert g.last_outcome == "restart_pending"


def test_terminal_not_hit_falls_through_to_reached(settled_maa):
    """终结点没命中就不许改结局：仍按 reached 校验，避免「声明了就当命中」。"""
    g = _graph(_Ctx(), _Job(done=True, succeeded=True))
    g._tasker.get_latest_node.side_effect = (
        lambda name: _node(name != "startup.restart.end"))
    assert g.run("startup.boot", reached="startup.done",
                 terminals={"startup.restart.end": "restart_pending"}) is True
    assert g.last_outcome == "reached"


def test_stall_window_reports_stalled(settled_maa):
    """画面不更新且无节点命中：按无进展判死，结局是 stalled 而不是 deadline。"""
    g = _graph(_Ctx(), _Job(done=False))
    t0 = time.perf_counter()
    assert g.run("startup.boot", deadline_s=10.0, stall_s=0.2) is False
    assert g.last_outcome == "stalled"
    assert time.perf_counter() - t0 < 2.0, "无进展要当场收，不等总时限"


def test_frame_updates_suppress_stall(settled_maa, monkeypatch):
    """画面一直在动（帧号在前进）：装载慢也不算无进展，交给总时限。"""
    ctx = _Ctx()
    ids = iter(range(2, 10_000))

    def _fresh():
        return (object(), next(ids), 0.0, 5.0)

    ctx.capture.frame_with_age.side_effect = _fresh
    g = _graph(ctx, _Job(done=False))
    assert g.run("startup.boot", deadline_s=0.6, stall_s=0.25) is False
    assert g.last_outcome == "deadline"


def test_node_hits_suppress_stall(settled_maa):
    """画面冻住但还能认出页面（节点命中）：同样不算无进展。"""
    import threading

    g = _graph(_Ctx(), _Job(done=False))
    stop = threading.Event()

    def _tap():
        while not stop.is_set():
            g._last_hit_at = time.monotonic()
            time.sleep(0.05)

    t = threading.Thread(target=_tap, daemon=True)
    t.start()
    try:
        assert g.run("startup.boot", deadline_s=0.6, stall_s=0.25) is False
    finally:
        stop.set()
        t.join(timeout=1.0)
    assert g.last_outcome == "deadline"


def test_extend_deadlines_widens_deadline_only_for_declared_node(settled_maa):
    """命中声明节点时放宽总时限；未声明节点不放宽，放宽后仍受新上限约束，下轮重置。"""
    import threading

    g = _graph(_Ctx(), _Job(done=False))
    stop = threading.Event()

    def _hit(node_name: str):
        while not stop.is_set():
            g._publish_nav(node_name, phase="hit")
            time.sleep(0.03)

    # 未声明节点：仍按原 0.15s 截止，且不记放宽值
    t_other = threading.Thread(target=_hit, args=("startup.other",), daemon=True)
    t_other.start()
    try:
        t0 = time.perf_counter()
        assert g.run(
            "startup.boot",
            deadline_s=0.15,
            extend_deadlines={"startup.loading.updating": 0.6},
        ) is False
        elapsed = time.perf_counter() - t0
    finally:
        stop.set()
        t_other.join(timeout=1.0)
    assert g.last_outcome == "deadline"
    assert elapsed < 0.45
    assert g.last_extended_deadline_s is None

    # 声明节点命中：放宽到 0.6s，且到期仍会停
    stop2 = threading.Event()

    def _hit_updating():
        while not stop2.is_set():
            g._publish_nav("startup.loading.updating", phase="hit")
            time.sleep(0.03)

    t_upd = threading.Thread(target=_hit_updating, daemon=True)
    t_upd.start()
    try:
        t0 = time.perf_counter()
        assert g.run(
            "startup.boot",
            deadline_s=0.15,
            extend_deadlines={"startup.loading.updating": 0.6},
        ) is False
        elapsed = time.perf_counter() - t0
    finally:
        stop2.set()
        t_upd.join(timeout=1.0)
    assert g.last_outcome == "deadline"
    assert elapsed >= 0.55
    assert g.last_extended_deadline_s == 0.6

    # 下一轮不传 extend_deadlines 时必须重置，不得沿用上一轮的放宽值
    assert g.run("startup.boot", deadline_s=0.05) is False
    assert g.last_outcome == "deadline"
    assert g.last_extended_deadline_s is None


# ---------------- 动作桥的致命/可重试分类 ----------------

class _Argv:
    node_name = "startup.login.engine_start"
    custom_action_param = "{}"
    box = (100, 100, 20, 20)


class _BridgeGraph:
    """只实现 ClickAction 用到的几个入口。"""

    def __init__(self, ok: bool, reason: str):
        self._ok = ok
        self.last_click_error = reason
        self.fatal: list[str] = []
        self.lines: list[tuple[str, str]] = []
        self.ctx = MagicMock()

    def frame_size(self):
        return (1280, 720)

    def frame(self):
        return None

    def click(self, *a, **k):
        return self._ok

    def report_fatal(self, reason):
        self.fatal.append(reason)

    def _publish_intent(self, *args, **kwargs):
        pass

    def _log(self, msg, level="INFO"):
        self.lines.append((level, msg))


def test_unbound_gamepad_is_fatal():
    g = _BridgeGraph(ok=False, reason="gamepad_unbound")
    assert ng.ClickAction(g).run(None, _Argv()) is False
    assert g.fatal, "手柄未绑定是基础设施故障，重试没有意义"


def test_foreground_and_navigate_failures_are_retryable():
    for reason in ("not_foreground", "navigate", "submit"):
        g = _BridgeGraph(ok=False, reason=reason)
        assert ng.ClickAction(g).run(None, _Argv()) is False
        assert g.fatal == [], f"{reason} 是可重试条件，不能判致命"
