# -*- coding: utf-8 -*-
"""取证重试的判定内核：无副作用的可导入单元（不碰浏览器、不读机器状态）。

**为什么单独一个文件**：这段逻辑原来长在 `test_frontend_bridge_acceptance.py` 的
`_run` 里，而那个模块在 import 期就要探测浏览器，找不到就整模块 skip。跟着它走，
「只重试环境性失败 / 重试必须留痕 / 两次都挂才算失败」这几条契约会**恰好在没有
浏览器的机器上**被一起跳过——最需要它的环境反而不生效。判定与参数拼装搬到这里，
契约测试放在 `tests/test_acceptance_retry.py`，任何机器都会收集并执行。

这里只做三件事：

1. `EnvFailure`：把「环境性取证失败」与「页面真跑挂了」分成两类，前者可重试；
2. `dump_dom_args`：拼一次 `--dump-dom` 的命令行（每次尝试用独立 profile）；
3. `run_with_retry`：按给定的超时序列调 `attempt`，只对 `EnvFailure` 重试，
   每次重试都留痕（默认 `warnings.warn`，可另记进外部列表），两次都失败则抛
   `AssertionError` 并带上最后一次的原因。
"""
from __future__ import annotations

import time
import warnings
from collections.abc import Callable, Sequence
from typing import Any


class EnvFailure(Exception):
    """环境性取证失败（子进程超时 / 浏览器退出但没吐 DOM）：重试一次可能就好。

    页面自己跑挂了（DOM 在、验收结果不在）**不要**用这个类——那是真失败。
    """


def dump_dom_args(browser: Any, url: str, profile: Any, *,
                  window_size: str | None = None) -> list[str]:
    """一次 `--dump-dom` 取证的完整命令行。profile 由调用方给：每次尝试必须不同。"""
    args = [
        str(browser), "--headless=new", "--disable-gpu", "--no-first-run",
        "--no-default-browser-check", "--disable-extensions", "--disable-background-networking",
        "--no-sandbox", "--disable-dev-shm-usage",
        "--virtual-time-budget=16000",
    ]
    if window_size:
        args.append("--window-size=" + window_size)
    args += ["--user-data-dir=" + str(profile), "--dump-dom", url]
    return args


def run_with_retry(
    attempt: Callable[[int, float], Any],
    *,
    timeouts: Sequence[float],
    gap_s: float = 1.0,
    label: str = "",
    retry_log: list[str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    warn: Callable[..., None] = warnings.warn,
) -> Any:
    """跑 `attempt` 直到拿到结果；**只**对 `EnvFailure` 按 `timeouts` 重试。

    - `attempt(第几次, 本次超时)` 返回结果；抛 `EnvFailure` 表示这次是环境性失败。
    - 任何别的异常（含 `AssertionError`）原样向外抛：真失败不得靠重试掩盖。
    - 每次重试都留痕：`warn(...)` 落进 pytest 的 warnings summary（通过时也打印），
      同时追加进 `retry_log`（若给了）；不静默。
    - 全部尝试都是环境性失败：抛 `AssertionError`，文案带「连续 N 次」与最后原因。
    """
    attempts = len(timeouts)
    if attempts < 1:
        raise ValueError("timeouts 至少要给一个值")
    failure = ""
    for n, timeout in enumerate(timeouts, start=1):
        try:
            return attempt(n, timeout)
        except EnvFailure as exc:
            failure = str(exc) or exc.__class__.__name__
        if n < attempts:
            note = (f"[acceptance] 场景 {label} 第 {n} 次取证失败（{failure}），"
                    f"按环境性失败重试一次（{timeouts[n]}s）")
            if retry_log is not None:
                retry_log.append(note)
            warn(note, RuntimeWarning, stacklevel=2)
            sleep(gap_s)
    raise AssertionError(
        f"[acceptance] 场景 {label} 连续 {attempts} 次都拿不到取证：{failure}"
        f"（若每次都一样，就不是环境抖动，先查页面或浏览器版本）"
    )