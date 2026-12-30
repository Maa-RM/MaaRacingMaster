#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""大厅类模块起跑前的公共清场：只清全局遮挡与展示态，不强制回大厅或切模式。

与三层失败设计里的既有角色对齐（见 ``core/hall_return.py``）：

* 本模块管**起跑交接前**的通用清场——挡住业务入口的已知模态弹窗（月卡福利、
  签到、奖励继续）和挂机车展展示态先清掉，让模块不必各写一套弹窗判据；
* 清场目标由调用方用 ``accept_anchors`` 声明（本模块可接手直接干活的页面锚点，
  如大厅、选对手页、每日任务页）。清掉遮挡后任一锚点命中即交棒，业务能自己
  处理的页面（如残留结算）不会被打断；
* 只有「无遮挡」且「所有可接手锚点都确认未命中」时才按模板退出原语退一级。

``probe`` 三态纪律与 ``hall_return`` 一致：``not_ready``（查不成）只等重试，
绝不当成 ``miss`` 去驱动清场或退页面。调用前提：``graph`` 已挂载启动链资源包
（``STARTUP_PIPELINE`` / ``STARTUP_IMAGE_DIR``），以便清场图按名引用启动链的
识别规格而不复制参数。core 代码不点名任何 ``<module>.`` 节点（红线 1）。
"""
from __future__ import annotations

import time
from collections.abc import Sequence

PREPARE_DEADLINE_S = 20.0
STEP_DEADLINE_S = 10.0
MAX_EXIT_STEPS = 8
IDLE_POLL_S = 0.25

CLEAR_ENTRY = "hall_prepare.clear"
EXIT_ENTRY = "hall_prepare.exit"
STEP_DONE = "hall_prepare.step_done"
BLOCKER_ANCHOR = "hall_prepare.spec.blocker"


def _running(graph) -> bool:
    ctx = getattr(graph, "ctx", None)
    lifecycle = getattr(ctx, "lifecycle", None)
    return bool(getattr(lifecycle, "running", True))


def prepare_hall(
    graph,
    *,
    accept_anchors: Sequence[str],
    deadline_s: float = PREPARE_DEADLINE_S,
    max_exit_steps: int = MAX_EXIT_STEPS,
    clock=time.monotonic,
    sleep=time.sleep,
) -> bool:
    """在 ``graph`` 上做起跑前清场；到达可接手状态返回 True，超时或停止返回 False。

    每次只跑一小段闭合图任务（单动作 + 原生 ``wait_after_ms``，随后回到
    ``STEP_DONE`` 结束），每段之间重新只读探测画面，不以一次点击假定落地。
    返回值 False 不区分超时与停止——调用方结合自己的生命周期停止状态定业务终态。
    """
    accept = tuple(accept_anchors or ())
    if not accept:
        # 空调用方白名单会让「不在任何已知页」恒真，进而对干净大厅也按退出键。
        raise ValueError("prepare_hall 必须提供非空 accept_anchors")
    if not graph.load():
        return False

    deadline = clock() + max(0.0, float(deadline_s))
    exit_steps = 0
    while clock() < deadline:
        if not _running(graph):
            return False

        blocker = graph.probe(BLOCKER_ANCHOR)
        if blocker == "hit":
            graph.run(CLEAR_ENTRY, reached=STEP_DONE, deadline_s=STEP_DEADLINE_S)
            exit_steps = 0
            continue
        if blocker != "miss":
            # NOT_READY = 本次未取得遮挡证据；不能按无遮挡处理，也不能退页面。
            sleep(IDLE_POLL_S)
            continue

        unknown = False
        for anchor in accept:
            outcome = graph.probe(anchor)
            if outcome == "hit":
                return True
            if outcome != "miss":
                unknown = True
        if not _running(graph):
            return False
        if unknown:
            sleep(IDLE_POLL_S)
            continue

        if exit_steps < max_exit_steps:
            graph.run(EXIT_ENTRY, reached=STEP_DONE, deadline_s=STEP_DEADLINE_S)
            exit_steps += 1
        else:
            # 退出段数用尽但仍未回到可接手页：只等页面动画/在途跳转落定后再判。
            sleep(IDLE_POLL_S)
    return False
