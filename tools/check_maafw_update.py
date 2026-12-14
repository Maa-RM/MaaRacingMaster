"""MaaFW 上游版本巡检：仓库锁定的框架版本落后于上游时给 CI 警告（永不失败）。

为什么只警告不拦：升级要重跑发布锁清单、再走一次真机回归，不是 CI 能自动决定的事；
而且框架的小版本经常只是平台适配（macOS / iOS / 模拟器），与本项目的识别链无关。
把这种判断做成红灯，只会逼人习惯性忽略这道闸。

判据的两端：
  * 锁定版本 = `scripts/release/requirements-runtime-lock.txt` 里的 `maafw==x.y.z`。
    那是随包分发的实际版本；`requirements.txt` 是 `>=` 范围，不能当判据。
  * 上游版本 = PyPI JSON 的 releases 键。空文件列表的版本视为占位（已撤包）忽略；
    带 a/b/rc 后缀的单独归类，不参与「稳定版落后」判定——跨大版本的预发布
    由人判断要不要跟。

CI 警告走 GitHub Actions 的 `::warning::` 注解与步骤摘要，退出码恒为 0；
网络不可用时降级为 `::notice::`，不把上游抖动变成一次红灯。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PIN_FILE = REPO_ROOT / "scripts" / "release" / "requirements-runtime-lock.txt"
PACKAGE = "maafw"
PYPI_URL = f"https://pypi.org/pypi/{PACKAGE}/json"
FETCH_TIMEOUT_S = 10.0

_PIN_RE = re.compile(rf"^\s*{PACKAGE}\s*==\s*(\S+)\s*$", re.MULTILINE)
_VERSION_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)(.*)$")
# 预发布后缀的先后：dev < alpha < beta < rc < 稳定版。认不出的后缀按最低处理，
# 只影响「同号预发布之间」的排序，不影响稳定版判定。
_PHASES = {"dev": 0, "a": 1, "alpha": 1, "b": 2, "beta": 2, "rc": 3}
_STABLE_PHASE = 9


def parse_version(text: str) -> tuple[tuple[int, ...], bool] | None:
    """拆成（数字段, 是否预发布）。认不出的形状返回 None，不做猜测。"""
    m = _VERSION_RE.match(text.strip())
    if m is None:
        return None
    nums = tuple(int(x) for x in m.group(1).split("."))
    suffix = m.group(2).strip(".-_ ").lower()
    return nums, bool(suffix)


def _suffix_key(text: str) -> tuple[int, int]:
    """预发布后缀 → （阶段, 阶段内序号）。稳定版给最高阶段。"""
    m = _VERSION_RE.match(text.strip())
    suffix = m.group(2).strip(".-_ ").lower() if m else ""
    if not suffix:
        return _STABLE_PHASE, 0
    word = re.match(r"[a-z]+", suffix)
    phase = _PHASES.get(word.group(0), 0) if word else 0
    num = re.search(r"\d+", suffix)
    return phase, int(num.group(0)) if num else 0


def sort_key(text: str) -> tuple[tuple[int, ...], int, int]:
    """可比较的排序键：数字段 + 预发布阶段 + 阶段内序号。"""
    parsed = parse_version(text)
    nums = parsed[0] if parsed else ()
    phase, sub = _suffix_key(text)
    return (nums, phase, sub)


def compare(a: str, b: str) -> int:
    """a<b 返回 -1，相等 0，a>b 返回 1。数字段逐位比，缺位补零。"""
    ka, kb = sort_key(a), sort_key(b)
    width = max(len(ka[0]), len(kb[0]))
    na = ka[0] + (0,) * (width - len(ka[0]))
    nb = kb[0] + (0,) * (width - len(kb[0]))
    if na != nb:
        return -1 if na < nb else 1
    if ka[1:] != kb[1:]:
        return -1 if ka[1:] < kb[1:] else 1
    return 0


def read_pinned(path: Path = PIN_FILE) -> str:
    """读锁定版本；文件缺失或没有该包时抛错——巡检没有判据时不该假装绿。"""
    text = path.read_text(encoding="utf-8")
    m = _PIN_RE.search(text)
    if m is None:
        raise RuntimeError(f"{path} 里没有 `{PACKAGE}==x.y.z` 形式的锁定行")
    return m.group(1)


def pick_versions(versions: list[str]) -> tuple[str | None, str | None]:
    """从 PyPI 的版本集合里挑出最新稳定版与最新预发布版。"""
    stable: list[str] = []
    pre: list[str] = []
    for v in versions:
        parsed = parse_version(v)
        if parsed is None:
            continue
        (pre if parsed[1] else stable).append(v)
    newest_stable = max(stable, key=sort_key) if stable else None
    newest_pre = max(pre, key=sort_key) if pre else None
    return newest_stable, newest_pre


def build_verdict(pinned: str, newest_stable: str | None,
                  newest_pre: str | None) -> tuple[str, str]:
    """返回（级别, 文案）。级别只有 ok / warn 两种，落到 CI 就是 notice / warning。"""
    if newest_stable is None:
        return "ok", f"上游没有可用的稳定版信息（锁定 {pinned}），本轮跳过"
    parts: list[str] = []
    level = "ok"
    if compare(pinned, newest_stable) < 0:
        level = "warn"
        parts.append(
            f"仓库锁定 MaaFW {pinned}，上游稳定版已到 {newest_stable}——"
            f"升级前先看发布说明里有没有识别链相关改动，再重跑发布锁清单与真机回归"
        )
    else:
        parts.append(f"仓库锁定 MaaFW {pinned}，已是上游稳定版（{newest_stable}）")
    if newest_pre is not None and compare(newest_pre, newest_stable) > 0:
        parts.append(f"另有预发布 {newest_pre}，跨大版本，不纳入自动判断")
    return level, "；".join(parts)


def fetch_release_versions(url: str = PYPI_URL, timeout: float = FETCH_TIMEOUT_S) -> list[str]:
    """向 PyPI 取版本集合。只收**还有未撤回文件**的版本。

    PyPI 允许保留发布文件并把整版标记为 yanked（`"yanked": true`）：文件列表非空，
    但该版本已不该被当作升级目标。只判「文件列表非空」会让 CI 提示升级到一个被撤回的
    版本，所以每版至少要有一个 `yanked` 为假的文件才算数。
    """
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 —— 固定 https 地址
        payload = json.loads(resp.read().decode("utf-8"))
    releases = payload.get("releases") or {}
    versions: list[str] = []
    for version, files in releases.items():
        if not isinstance(files, list):
            continue
        if any(isinstance(f, dict) and not f.get("yanked") for f in files):
            versions.append(version)
    return versions


def _emit(level: str, message: str) -> None:
    tag = "warning" if level == "warn" else "notice"
    print(f"::{tag} title=MaaFW 版本巡检::{message}")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        icon = "⚠️" if level == "warn" else "✅"
        with Path(summary_path).open("a", encoding="utf-8") as fh:
            fh.write(f"{icon} {message}\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="检查锁定 MaaFW 版本是否落后于上游")
    ap.add_argument("--pin-file", type=Path, default=PIN_FILE, help="锁定清单路径")
    ap.add_argument("--url", default=PYPI_URL, help="版本查询地址（测试用）")
    args = ap.parse_args(argv)

    try:
        pinned = read_pinned(args.pin_file)
    except (OSError, RuntimeError) as exc:
        _emit("ok", f"读不到锁定版本，本轮跳过巡检：{exc}")
        return 0

    try:
        versions = fetch_release_versions(args.url)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        _emit("ok", f"上游版本查询失败，本轮跳过巡检（锁定 {pinned}）：{exc}")
        return 0

    newest_stable, newest_pre = pick_versions(versions)
    level, message = build_verdict(pinned, newest_stable, newest_pre)
    _emit(level, message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
