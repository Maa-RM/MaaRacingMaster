# -*- coding: utf-8 -*-
"""重启衔接依赖的两条会话能力（ADR-0018）。

补丁日的「计划内重启」要在同一步骤里跑第二张启动图，这要求会话做到两件
以前没做过的事：

1. **换图**：同一会话第二次 `graph()` 必须先把上一张收摊，收不干净就拒绝继续
   （两张图共用一个 ctx，旧图未收摊就叠原生回调）；
2. **重接**：`start()` 是幂等的，重启后重连必须走 `relink()`，且要先停旧采集器
   ——它的句柄随旧进程一起失效，不停就永远是那只死的。
"""
from __future__ import annotations

import pytest

from maaracing_master.core import controller as ctl
from maaracing_master.core import nav_graph as ng


class _App:
    def __init__(self):
        self._teardown_quarantine: list = []
        self.events: list[str] = []
        self._wgc_capture = None
        self.ctx = object()

    def connect(self, grp=None):
        self.events.append("connect")
        return True

    def _stop_wgc_capture(self):
        self.events.append("stop_capture")
        self._wgc_capture = None

    def _start_wgc_capture(self, grp=None):
        self.events.append("start_capture")
        self._wgc_capture = _Cap()

    def release_step_session(self, grp=None):
        self.events.append("release")


class _Cap:
    is_running = True


class _FakeGraph:
    def __init__(self, ctx, settled: bool = True):
        self.settled = settled
        self.shutdown_calls = 0

    def set_log_group(self, gid):
        pass

    def add_plugin(self, pipeline, image_dir):
        pass

    def shutdown(self):
        self.shutdown_calls += 1
        return self.settled


@pytest.fixture()
def fake_graphs(monkeypatch):
    monkeypatch.setattr(ng, "NavGraph", _FakeGraph)


def test_second_graph_retires_the_first(fake_graphs):
    app = _App()
    session = ctl.StepSession(app, {"game_link"})
    g1 = session.graph("pipeline.json", "image")
    g2 = session.graph("pipeline.json", "image")
    assert g2 is not g1
    assert g1.shutdown_calls == 1, "换图必须先收摊，否则原生句柄叠在同一个 ctx 上"


def test_unsettled_graph_blocks_replacement(fake_graphs):
    """未收摊的图不能默默被覆盖：隔离持有，并拒绝在同一会话里再建第二张。"""
    app = _App()
    session = ctl.StepSession(app, {"game_link"})
    g1 = session.graph("pipeline.json", "image")
    g1.settled = False
    with pytest.raises(RuntimeError, match="未收摊"):
        session.graph("pipeline.json", "image")
    assert app._teardown_quarantine == [g1]


def test_unsettled_swap_keeps_host_resources_and_locks_session(fake_graphs):
    """换图收不干净时，会话必须锁死：既不再建图，也不把宿主资源还给控制器。

    历史上 `_retire_graph` 摘掉引用后只把旧图塞进隔离区；`close()` 见 `_graph`
    为空就以为干净，照样 release——原生 worker 还在跑，随后销毁句柄会崩。
    """
    app = _App()
    session = ctl.StepSession(app, {"game_link", "wgc_capture"})
    assert session.start() is True
    g1 = session.graph("pipeline.json", "image")
    g1.settled = False
    with pytest.raises(RuntimeError, match="未收摊"):
        session.graph("pipeline.json", "image")
    assert session.close() is False, "旧图没退，这次会话就不能算收尾完成"
    assert "release" not in app.events, "worker 还活着时不许还宿主资源"
    assert session.close() is False, "幂等也不能把失败改口成成功"
    with pytest.raises(RuntimeError, match="未收摊"):
        session.graph("pipeline.json", "image")  # 锁死后不能再建第二张图
    app = _App()
    session = ctl.StepSession(app, {"game_link", "wgc_capture"})
    assert session.relink() is True
    assert app.events == ["connect", "stop_capture", "start_capture"]


def test_relink_reports_capture_not_ready(monkeypatch):
    app = _App()
    monkeypatch.setattr(app, "_start_wgc_capture", lambda grp=None: None)
    session = ctl.StepSession(app, {"wgc_capture"})
    assert session.relink() is False
