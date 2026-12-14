# -*- coding: utf-8 -*-
"""取证重试的契约：只重试环境性失败、重试必须可见、两次都挂才算失败。

**为什么单独一个文件**：这些断言测的是判定内核（`tests/acceptance_retry.py`），
不是浏览器。之前它们长在 `test_frontend_bridge_acceptance.py` 里，被那条模块级
`skipif(not HEADLESS_OK)` 顺带管住——没装浏览器 / 探测没过的机器上一条都不跑，
契约恰好在最需要它的环境里不存在。本文件只 import 判定内核，不触发任何浏览器
探测，因此在无浏览器环境也必须被收集并全部通过。
"""
from __future__ import annotations

import pytest

from tests.acceptance_retry import EnvFailure, dump_dom_args, run_with_retry

# 与真机一致的两段超时：首次 180s，重试 120s。
TIMEOUTS = (180.0, 120.0)


class _Attempts:
    """按队列回放 attempt 的行为，并记下每次拿到的（第几次, 超时）。"""

    def __init__(self, *outcomes):
        self.queue = list(outcomes)
        self.calls: list[tuple[int, float]] = []

    def __call__(self, n, timeout):
        self.calls.append((n, timeout))
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _no_sleep(_seconds):
    return None


def test_env_failure_is_retried_once_and_reported():
    """子进程超时：重试一次，且重试**必须**打印第几次与原因（不能静默）。"""
    attempts = _Attempts(EnvFailure("子进程 180.0s 内没退出（没吐出 DOM）"), {"hidden": True})
    log: list[str] = []
    with pytest.warns(RuntimeWarning, match="第 1 次取证失败"):
        out = run_with_retry(attempts, timeouts=TIMEOUTS, gap_s=0.0,
                             label="normal", retry_log=log, sleep=_no_sleep)
    assert out == {"hidden": True}
    assert attempts.calls == [(1, 180.0), (2, 120.0)], "首次 180s、重试 120s，各一次"
    assert len(log) == 1, "重试只发生一次，也只留一条痕"
    assert "第 1 次" in log[0] and "重试一次" in log[0] and "normal" in log[0]


def test_browser_that_printed_no_dom_is_retried():
    """退出码正常但 stdout 没有 DOM：同属环境性失败，重试一次。"""
    attempts = _Attempts(
        EnvFailure("浏览器退出但没输出 DOM（退出 1，stdout 0 字节）"),
        {"hidden": False},
    )
    log: list[str] = []
    with pytest.warns(RuntimeWarning, match="没输出 DOM"):
        out = run_with_retry(attempts, timeouts=TIMEOUTS, gap_s=0.0,
                             label="envfail", retry_log=log, sleep=_no_sleep)
    assert out == {"hidden": False}
    assert len(attempts.calls) == 2
    assert len(log) == 1


def test_two_environment_failures_still_fail():
    """两次都拿不到取证：照常判红，且只重试一次（不无限循环、不掩盖）。"""
    attempts = _Attempts(
        EnvFailure("子进程 180.0s 内没退出（没吐出 DOM）"),
        EnvFailure("子进程 120.0s 内没退出（没吐出 DOM）"),
    )
    log: list[str] = []
    with pytest.warns(RuntimeWarning), pytest.raises(AssertionError, match="连续 2 次"):
        run_with_retry(attempts, timeouts=TIMEOUTS, gap_s=0.0,
                       label="latepopup", retry_log=log, sleep=_no_sleep)
    assert attempts.calls == [(1, 180.0), (2, 120.0)]
    assert len(log) == 1, "第二次失败就判红，不再循环"


def test_hard_failure_is_not_retried():
    """页面写出了 DOM 却没有验收结果 = 页面自己跑挂了：真失败，一次都不重试。"""
    attempts = _Attempts(AssertionError("页面写出了 DOM 但没有验收结果（环境性重试不覆盖这类）"))
    log: list[str] = []
    with pytest.raises(AssertionError, match="没有验收结果"):
        run_with_retry(attempts, timeouts=TIMEOUTS, gap_s=0.0,
                       label="dashfail", retry_log=log, sleep=_no_sleep)
    assert attempts.calls == [(1, 180.0)], "真失败不得靠重试掩盖"
    assert log == [], "没有重试就不该留重试痕"


def test_payload_is_returned_verbatim():
    """取证拿到但数值不对，是调用方的断言：内核只负责原样交回结果。"""
    payload = {"hidden": False, "step": "预热"}
    attempts = _Attempts(payload)
    log: list[str] = []
    out = run_with_retry(attempts, timeouts=TIMEOUTS, gap_s=0.0,
                         label="normal", retry_log=log, sleep=_no_sleep)
    assert out is payload
    assert attempts.calls == [(1, 180.0)]
    assert log == []


def test_each_attempt_gets_its_own_profile_and_window_size():
    """每次尝试的命令行必须带不同的 profile（上一次挂住的子进程会占着旧的不放）。"""
    first = dump_dom_args("edge", "file:///tmp/index.html", "profile-normal-1")
    second = dump_dom_args("edge", "file:///tmp/index.html", "profile-normal-2",
                           window_size="765,510")
    assert "--dump-dom" in first and first[-1] == "file:///tmp/index.html"
    assert "profile-normal-1" in " ".join(first)
    assert "profile-normal-2" in " ".join(second)
    assert "--user-data-dir=profile-normal-1" not in second, "重试不得复用上一次的 profile"
    assert "--window-size=765,510" in second and "--window-size=765,510" not in first