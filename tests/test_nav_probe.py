# -*- coding: utf-8 -*-
"""A5：`NavGraph.probe()` 的只读契约、结果提交闸门与墓碑生命周期。

设计依据（A0 实测，见 `tools/maafw_audit/probe_a0/`）：
  - `stopping=True` 时框架**忽略**新任务 → `probe()` 必须在入口直接拒绝；
  - 桥异常时 `job.succeeded` 仍为 True → 结果只能以容器记录为准；
  - 只标记 stale 不够 → 提交侧必须检查记录仍为 `pending`。

maafw 的 C 句柄对象不能在 pytest 进程内反复构造，本文件沿用
`test_nav_graph_runner.py` 的口径：把 maa 工厂换成纯 Python 桩，只测 Python 逻辑。
"""
from __future__ import annotations

import json
import time
from unittest.mock import MagicMock

import numpy as np
import pytest

try:
    from maaracing_master.core import nav_graph as ng

    _RUNTIME_OK, _RUNTIME_ERR = True, ""
except Exception as exc:  # noqa: BLE001
    _RUNTIME_OK, _RUNTIME_ERR = False, str(exc)

pytestmark = pytest.mark.skipif(
    not _RUNTIME_OK, reason=f"需要完整运行时依赖（maa/…）：{_RUNTIME_ERR}"
)

class _Capture:
    """RGB 帧源桩：左上角像素固定为 (10, 20, 30)，便于验通道序。"""

    def __init__(self) -> None:
        self.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.frame[:, :] = (10, 20, 30)

    def frame_with_age(self):
        return (self.frame, 42, 123456789, 0.0)


class _Job:
    """任务桩：`done` 由测试控制，`succeeded` 恒真（模拟桥异常时的真实行为）。"""

    def __init__(self, done_after: float | None = None):
        self.succeeded = True
        self._until = None if done_after is None else time.monotonic() + done_after

    @property
    def done(self) -> bool:
        return self._until is not None and time.monotonic() >= self._until

    def finish_now(self) -> None:
        self._until = 0.0

    def wait(self):
        return self


def _graph(pure_maa, tmp_path, job, *, stopping: bool = False):
    nav = tmp_path / "nav"
    nav.mkdir()
    (nav / "t.json").write_text(
        json.dumps({"t": {"recognition": "DirectHit", "action": "DoNothing"}}),
        encoding="utf-8")
    (tmp_path / "img").mkdir()
    ctx = MagicMock()
    ctx.capture.frame_with_age = _Capture().frame_with_age
    graph = ng.NavGraph(ctx)
    graph.add_plugin(nav, tmp_path / "img")
    graph._resource.post_pipeline.return_value.wait.return_value.failed = False
    graph._tasker.stopping = stopping
    graph._tasker.post_task.return_value = job
    return graph


# ---------- 入口硬门控 ----------


def test_probe_refuses_when_stopping_without_side_effects(pure_maa, tmp_path):
    """stopping 时直接 NOT_READY：不建记录、不提交任务。

    A0 已证框架在 stopping 期间忽略新任务；若仍走「建记录→提交→等待→超时」，
    只是把已知的框架行为包装成一次无意义的任务尝试。
    """
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0), stopping=True)
    assert graph.probe("speedrush.驾驶页锚点") is ng.ProbeOutcome.NOT_READY
    graph._tasker.post_task.assert_not_called()
    assert graph._probe_records == {}


# ---------- 结果提交 ----------


def test_probe_hit_returns_hit(pure_maa, tmp_path):
    """桥提交命中 → HIT，且记录在返回前被清掉（不残留）。"""
    job = _Job(done_after=0.0)
    graph = _graph(pure_maa, tmp_path, job)
    seen: dict[str, str] = {}

    def post(entry, pipeline_override=None):
        pid = pipeline_override[ng.PROBE_ENTRY]["action"]["param"][
            "custom_action_param"]["probe_id"]
        seen["pid"] = pid
        assert graph._commit_probe(pid, outcome=ng.ProbeOutcome.HIT) is True
        return job

    graph._tasker.post_task.side_effect = post
    assert graph.probe("speedrush.驾驶页锚点") is ng.ProbeOutcome.HIT
    assert seen["pid"] not in graph._probe_records


def test_probe_committed_miss_returns_miss(pure_maa, tmp_path):
    """桥完成了识别且未命中 → MISS（有效负证据）。"""
    job = _Job(done_after=0.0)
    graph = _graph(pure_maa, tmp_path, job)

    def post(entry, pipeline_override=None):
        pid = pipeline_override[ng.PROBE_ENTRY]["action"]["param"][
            "custom_action_param"]["probe_id"]
        assert graph._commit_probe(pid, outcome=ng.ProbeOutcome.MISS) is True
        return job

    graph._tasker.post_task.side_effect = post
    assert graph.probe("speedrush.驾驶页锚点") is ng.ProbeOutcome.MISS


def test_probe_not_ready_when_bridge_silent(pure_maa, tmp_path):
    """任务结束但桥没提交（任务失败/节点没跑到）→ NOT_READY，不是 MISS。"""
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    assert graph.probe("speedrush.驾驶页锚点") is ng.ProbeOutcome.NOT_READY


def test_probe_bridge_error_is_not_ready(pure_maa, tmp_path):
    """桥异常写 error：即使 job.succeeded 为真，也不构成未命中证据。"""
    job = _Job(done_after=0.0)
    graph = _graph(pure_maa, tmp_path, job)

    def post(entry, pipeline_override=None):
        pid = pipeline_override[ng.PROBE_ENTRY]["action"]["param"][
            "custom_action_param"]["probe_id"]
        graph._commit_probe(pid, outcome=ng.ProbeOutcome.NOT_READY,
                            error="RuntimeError: boom")
        return job

    graph._tasker.post_task.side_effect = post
    assert graph.probe("speedrush.驾驶页锚点") is ng.ProbeOutcome.NOT_READY


def test_probe_submit_error_is_not_ready(pure_maa, tmp_path):
    """提交任务抛异常 → NOT_READY，记录被清掉，不留墓碑。"""
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    graph._tasker.post_task.side_effect = RuntimeError("post failed")
    assert graph.probe("speedrush.驾驶页锚点") is ng.ProbeOutcome.NOT_READY
    assert graph._probe_records == {}


def test_probe_refuses_after_stop_request(pure_maa, tmp_path):
    """停止在途 → NOT_READY，不建记录、不提交新任务。"""
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    graph.ctx.lifecycle.running = False
    assert graph.probe("speedrush.驾驶页锚点") is ng.ProbeOutcome.NOT_READY
    graph._tasker.post_task.assert_not_called()
    assert graph._probe_records == {}


def _run_probe_action(graph, context):
    """直接驱动桥：建一条 pending 记录，返回提交后的记录。"""
    action = ng.ProbeAction(graph)
    argv = MagicMock()
    argv.custom_action_param = json.dumps({"probe_id": "p1", "node": "speedrush.驾驶页锚点"})
    with graph._probe_lock:
        graph._probe_records["p1"] = ng._ProbeRecord()
    assert action.run(context, argv) is True
    return graph._probe_records["p1"]


def test_probe_action_frame_missing_reports_not_ready(pure_maa, tmp_path):
    """取帧失败 → NOT_READY，不能压成 hit=False。"""
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    graph.ctx.capture.frame_with_age = lambda: (None, 0, 0, float("inf"))
    rec = _run_probe_action(graph, MagicMock())
    assert rec.status == "completed"
    assert rec.outcome is ng.ProbeOutcome.NOT_READY
    assert "截图失败" in rec.error


def test_probe_action_no_detail_reports_not_ready(pure_maa, tmp_path):
    """框架返回 None（无识别详情）→ NOT_READY。"""
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    context = MagicMock()
    context.run_recognition.return_value = None
    rec = _run_probe_action(graph, context)
    assert rec.outcome is ng.ProbeOutcome.NOT_READY
    assert "无识别详情" in rec.error


def test_probe_action_recognizer_error_reports_not_ready(pure_maa, tmp_path):
    """识别器自报数据错误（如模板不可读）→ NOT_READY。"""
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    context = MagicMock()
    context.run_recognition.return_value = MagicMock(
        hit=False, detail={"error": "模板不可读"})
    rec = _run_probe_action(graph, context)
    assert rec.outcome is ng.ProbeOutcome.NOT_READY
    assert rec.error == "模板不可读"


def test_probe_action_valid_miss_reports_miss(pure_maa, tmp_path):
    """识别完成且未命中（无数据错误）→ MISS。"""
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    context = MagicMock()
    context.run_recognition.return_value = MagicMock(hit=False, detail={"score": 0.12})
    rec = _run_probe_action(graph, context)
    assert rec.outcome is ng.ProbeOutcome.MISS
    assert rec.error == ""


def test_probe_action_zero_box_hit_reports_not_ready(pure_maa, tmp_path):
    """回调异常时 MaaFW 仍返回 hit=True 与零面积框：不能当 HIT 或 MISS。

    零框不是页面证据，只能归入本次未取得结果。否则上层会把异常当「页面在位」，
    继续派发依赖该页面的动作。
    """
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    context = MagicMock()
    context.run_recognition.return_value = MagicMock(
        hit=True, box=(0, 0, 0, 0), detail={})
    rec = _run_probe_action(graph, context)
    assert rec.outcome is ng.ProbeOutcome.NOT_READY
    assert "识别框为空" in rec.error


def test_commit_rejects_stale_and_unknown_ids(pure_maa, tmp_path):
    """提交闸门：stale 与不存在的 id 一律拒绝，绝不重建、绝不覆盖。"""
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    with graph._probe_lock:
        rec = ng._ProbeRecord()
        rec.status = "stale"
        graph._probe_records["p-stale"] = rec
    assert graph._commit_probe("p-stale", outcome=ng.ProbeOutcome.HIT) is False
    assert graph._probe_records["p-stale"].status == "stale"
    assert graph._probe_records["p-stale"].outcome is None
    assert graph._commit_probe("p-missing", outcome=ng.ProbeOutcome.HIT) is False
    assert "p-missing" not in graph._probe_records


# ---------- 超时与墓碑 ----------


def test_probe_timeout_settled_returns_not_ready_and_drops_record(
        pure_maa, tmp_path, monkeypatch):
    """超时但收摊确认 → NOT_READY（页面状态未知），记录删除；迟到回写无记录可写。"""
    monkeypatch.setattr(ng, "PROBE_BUDGET_S", 0.05)
    monkeypatch.setattr(ng, "PROBE_SETTLE_TIMEOUT_S", 0.1)
    job = _Job(done_after=None)
    graph = _graph(pure_maa, tmp_path, job)
    seen: dict[str, str] = {}

    def post(entry, pipeline_override=None):
        seen["pid"] = pipeline_override[ng.PROBE_ENTRY]["action"]["param"][
            "custom_action_param"]["probe_id"]
        return job

    graph._tasker.post_task.side_effect = post
    # 停止请求让任务句柄结束（模拟框架收摊成功）
    graph._tasker.post_stop.side_effect = lambda: job.finish_now() or _Job(done_after=0.0)

    assert graph.probe("speedrush.驾驶页锚点") is ng.ProbeOutcome.NOT_READY
    assert seen["pid"] not in graph._probe_records
    # 迟到回执：记录已删，不能重建
    assert graph._commit_probe(seen["pid"], outcome=ng.ProbeOutcome.HIT) is False
    assert seen["pid"] not in graph._probe_records


def test_probe_timeout_unsettled_returns_not_ready_and_keeps_tombstone(
        pure_maa, tmp_path, monkeypatch):
    """收摊没确认 → NOT_READY，墓碑保留；迟到回写被丢弃。"""
    monkeypatch.setattr(ng, "PROBE_BUDGET_S", 0.05)
    monkeypatch.setattr(ng, "PROBE_SETTLE_TIMEOUT_S", 0.1)
    job = _Job(done_after=None)  # 永不结束：收摊必失败
    graph = _graph(pure_maa, tmp_path, job)
    seen: dict[str, str] = {}

    def post(entry, pipeline_override=None):
        seen["pid"] = pipeline_override[ng.PROBE_ENTRY]["action"]["param"][
            "custom_action_param"]["probe_id"]
        return job

    graph._tasker.post_task.side_effect = post
    graph._tasker.post_stop.side_effect = lambda: _Job(done_after=None)

    assert graph.probe("speedrush.驾驶页锚点") is ng.ProbeOutcome.NOT_READY
    rec = graph._probe_records[seen["pid"]]
    assert rec.status == "stale"
    # 迟到回写：不能复活、不能覆盖
    assert graph._commit_probe(seen["pid"], outcome=ng.ProbeOutcome.HIT) is False
    assert graph._probe_records[seen["pid"]].status == "stale"
    assert graph._probe_records[seen["pid"]].outcome is None


def test_tombstone_swept_only_when_framework_idle(pure_maa, tmp_path):
    """确认空闲后的下一次 probe 会清墓碑；stopping 时不清也不提交。"""
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    with graph._probe_lock:
        rec = ng._ProbeRecord()
        rec.status = "stale"
        graph._probe_records["p-old"] = rec

    graph._tasker.stopping = True
    assert graph.probe("x") is ng.ProbeOutcome.NOT_READY
    assert "p-old" in graph._probe_records          # stopping 时不清墓碑
    graph._tasker.post_task.assert_not_called()

    graph._tasker.stopping = False
    graph.probe("x")
    assert "p-old" not in graph._probe_records      # 空闲后清掉


# ---------- 取帧通道 ----------


def test_probe_frame_converts_rgb_to_bgr(pure_maa, tmp_path):
    """capture 返回 RGB，框架契约要 BGR：桥必须先转，否则二次错色。"""
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    frame = graph.probe_frame()
    assert frame is not None
    assert tuple(frame[0, 0]) == (30, 20, 10)


def test_probe_frame_returns_none_when_capture_missing(pure_maa, tmp_path):
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    graph.ctx.capture.frame_with_age = lambda: (None, 0, 0, float("inf"))
    assert graph.probe_frame() is None


def test_probe_entry_override_zeroes_framework_pace(pure_maa, tmp_path):
    """入口 override 必须**显式**零掉 pre_delay / post_delay / rate_limit。

    不写就吃框架默认（各 200ms），一次「只读看一眼」白等 400ms。2026-11-07
    实机因此把驾驶主循环从 20Hz 压到 1.1Hz（每拍两次查询 = 800ms），深度帧
    100% 超龄、视角确认失败、阶段中止。这是回归锁，不是风格要求。
    """
    graph = _graph(pure_maa, tmp_path, _Job(done_after=0.0))
    captured: dict = {}

    def post(entry, pipeline_override=None):
        captured.update(pipeline_override[ng.PROBE_ENTRY])
        return _Job(done_after=0.0)

    graph._tasker.post_task.side_effect = post
    graph.probe("speedrush.驾驶页锚点")

    assert captured.get("pre_delay") == 0, "漏写 pre_delay 会吃框架默认 200ms"
    assert captured.get("post_delay") == 0, "漏写 post_delay 会吃框架默认 200ms"
    assert captured.get("rate_limit") == 0
    assert captured["recognition"] == {"type": "DirectHit"}
    # 参数必须是 dict（传字符串会被二次编码）
    param = captured["action"]["param"]["custom_action_param"]
    assert isinstance(param, dict)
