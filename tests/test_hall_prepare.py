# -*- coding: utf-8 -*-
"""大厅类模块起跑前的公共清场（core.hall_prepare）行为契约。

锁六件事：
1. 起点已干净时零任务、零点击，直接把锚点交给业务；
2. 遮挡弹窗/展示态先清再交棒，且清遮挡段绝不按退出键；
3. 只读探测未就绪（NOT_READY）不当成未命中，不在未知画面上发退出动作；
4. 业务锚点自报可接手页命中即交棒，不在业务页上强行退大厅；
5. 未知页退出原语有段数与总时长双上限；
6. 停止信号与图加载失败即时收手，空调用参数在触碰屏幕前拒绝。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from maaracing_master.core import hall_prepare as hp

ACCEPT = ("mod.hall_anchor",)


class _FakeGraph:
    def __init__(self, probes=None, *, running=True, load_ok=True):
        self._probes = dict(probes or {})
        self.probed: list[str] = []
        self.runs: list[tuple[str, str | None, float | None]] = []
        self.ctx = SimpleNamespace(
            lifecycle=SimpleNamespace(running=running))
        self._load_ok = load_ok
        self._loaded = False
        self.on_run = None

    def load(self):
        self._loaded = True
        return self._load_ok

    def probe(self, node, *, budget_s=None):
        self.probed.append(node)
        seq = self._probes.get(node)
        if not seq:
            return "miss"
        val = seq.pop(0) if len(seq) > 1 else seq[0]
        return val

    def run(self, entry, reached=None, deadline_s=None, terminals=None):
        assert self._loaded, "必须先 load 再 run"
        self.runs.append((entry, reached, deadline_s))
        if self.on_run is not None:
            self.on_run(entry)
        return True


class _Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(seconds, 0.01)


def test_clean_accept_anchor_hands_off_without_running_any_task():
    graph = _FakeGraph({
        hp.BLOCKER_ANCHOR: ["miss"],
        ACCEPT[0]: ["hit"],
    })
    assert hp.prepare_hall(graph, accept_anchors=ACCEPT) is True
    assert graph.runs == [], "干净起点不应触发任何跑图动作"


def test_business_page_accept_anchor_skips_exit_even_if_not_hall():
    graph = _FakeGraph({
        hp.BLOCKER_ANCHOR: ["miss"],
        ACCEPT[0]: ["hit"],
    })
    assert hp.prepare_hall(graph, accept_anchors=ACCEPT) is True
    assert hp.CLEAR_ENTRY not in [r[0] for r in graph.runs]
    assert hp.EXIT_ENTRY not in [r[0] for r in graph.runs]


def test_blocker_is_cleared_first_then_hands_off():
    graph = _FakeGraph({
        hp.BLOCKER_ANCHOR: ["hit", "miss"],
        ACCEPT[0]: ["hit"],
    })
    assert hp.prepare_hall(graph, accept_anchors=ACCEPT) is True
    entries = [r[0] for r in graph.runs]
    assert entries == [hp.CLEAR_ENTRY], "遮挡存在时只跑清遮挡段，不按退出键"
    assert graph.runs[0][1] == hp.STEP_DONE


def test_blocker_clear_resets_exit_budget():
    clock = _Clock()
    graph = _FakeGraph({
        hp.BLOCKER_ANCHOR: ["miss", "hit", "miss"],
        ACCEPT[0]: ["miss", "miss", "hit"],
    })
    assert hp.prepare_hall(
        graph, accept_anchors=ACCEPT, max_exit_steps=1,
        clock=clock, sleep=clock.sleep) is True
    entries = [r[0] for r in graph.runs]
    assert entries == [hp.EXIT_ENTRY, hp.CLEAR_ENTRY, hp.EXIT_ENTRY]


def test_not_ready_blocker_never_triggers_run_or_exit():
    clock = _Clock()
    graph = _FakeGraph({
        hp.BLOCKER_ANCHOR: ["not_ready", "not_ready", "miss"],
        ACCEPT[0]: ["hit"],
    })
    assert hp.prepare_hall(
        graph, accept_anchors=ACCEPT, clock=clock, sleep=clock.sleep) is True
    assert len(graph.runs) == 0, "前两轮探测未就绪不能当未命中去跑动作"

    clock2 = _Clock()
    graph2 = _FakeGraph({hp.BLOCKER_ANCHOR: ["not_ready"]})
    assert hp.prepare_hall(
        graph2, accept_anchors=ACCEPT, deadline_s=1.0,
        clock=clock2, sleep=clock2.sleep) is False
    assert graph2.runs == []


def test_not_ready_accept_anchor_defers_exit_step():
    clock = _Clock()
    graph = _FakeGraph({
        hp.BLOCKER_ANCHOR: ["miss"],
        ACCEPT[0]: ["not_ready"],
    })
    assert hp.prepare_hall(
        graph, accept_anchors=ACCEPT, deadline_s=1.0,
        clock=clock, sleep=clock.sleep) is False
    assert graph.runs == [], "业务锚点未查成时不能当不在大厅去点返回"


def test_unknown_page_exit_steps_have_hard_count_and_time_bounds():
    clock = _Clock()
    graph = _FakeGraph({
        hp.BLOCKER_ANCHOR: ["miss"],
        ACCEPT[0]: ["miss"],
    })
    assert hp.prepare_hall(
        graph, accept_anchors=ACCEPT, deadline_s=30.0, max_exit_steps=3,
        clock=clock, sleep=clock.sleep) is False
    exits = [r for r in graph.runs if r[0] == hp.EXIT_ENTRY]
    assert len(exits) == 3
    assert clock.now - 100.0 <= 30.0 + 5.0


def test_stop_signal_returns_false_immediately():
    graph = _FakeGraph({hp.BLOCKER_ANCHOR: ["hit"]}, running=True)
    graph.on_run = lambda entry: setattr(
        graph.ctx.lifecycle, "running", False)
    assert hp.prepare_hall(graph, accept_anchors=ACCEPT) is False


def test_load_failure_stops_before_probing():
    graph = _FakeGraph(load_ok=False)
    assert hp.prepare_hall(graph, accept_anchors=ACCEPT) is False
    assert graph.probed == [] and graph.runs == []


def test_empty_accept_anchors_rejected_before_touching_graph():
    graph = _FakeGraph()
    with pytest.raises(ValueError):
        hp.prepare_hall(graph, accept_anchors=())
    assert graph.probed == [] and graph.runs == []


def test_cleaner_json_uses_only_maarim_bridges_and_loops_to_step_done():
    path = (Path(__file__).resolve().parents[1] / "maaracing_master" / "core"
            / "resources" / "pipeline" / "hall_prepare.json")
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc[hp.CLEAR_ENTRY]["next"][-1] == hp.STEP_DONE
    assert doc[hp.EXIT_ENTRY]["next"][-1] == hp.STEP_DONE
    assert doc[hp.STEP_DONE]["attach"].get("_end") is True
    for name, node in doc.items():
        assert not name.startswith(("manager_", "daily_", "motorcade", "infinite_"))
        rec = node.get("recognition", {})
        if isinstance(rec, dict) and rec.get("type") == "Custom":
            assert rec["param"]["custom_recognition"].startswith("MaaRM_")
        act = node.get("action", {})
        if isinstance(act, dict) and act.get("type") == "Custom":
            assert act["param"]["custom_action"].startswith("MaaRM_")
        for key in ("next", "on_error"):
            refs = node.get(key) or []
            for ref in refs:
                assert not ref.startswith("startup."), (
                    f"{name}.{key} 不得跳进启动链入口：{ref}")
