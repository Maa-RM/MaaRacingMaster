# -*- coding: utf-8 -*-
"""pyright 错误计数棘轮：把当前错误数钉成基线，只拦**新增**。

为什么是计数棘轮而不是一次清零：`tools/` 与 `scripts/` 长期不在类型检查面内，
一次纳入会同时曝光历史写法与真实缺陷，混在一个改动里既没法评审也没法回滚。
先按目录纳入检查、把此刻的错误数记成基线，此后任何新增错误都红，允许逐条往下收。

用法::

    python tools/pyright_ratchet.py            # 与基线比较，超基线即退出 1
    python tools/pyright_ratchet.py --update   # 用当前计数刷新基线（收紧时手动跑）
    python tools/pyright_ratchet.py --json     # 额外打印 pyright 原始摘要

口径：检查面与 CI 一致（`maaracing_master tools scripts`，配置见 `pyrightconfig.json`），
只取 `summary.errorCount`；`warning` 不进门槛——可选依赖未安装会稳定产生两条
`reportMissingImports`，那是环境事实而不是退化。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BASELINE = Path(__file__).resolve().parent / "pyright_baseline.json"
TARGETS = ("maaracing_master", "tools", "scripts")


def verdict(current: int, baseline: int) -> tuple[bool, str]:
    """返回（是否放行, 说明）。只拦新增；低于基线时提示可以收紧。"""
    if current > baseline:
        return False, f"pyright 错误 {current} 条 > 基线 {baseline} 条：新增 {current - baseline} 条"
    if current < baseline:
        return True, f"pyright 错误 {current} 条 < 基线 {baseline} 条：可跑 --update 把基线收紧到 {current}"
    return True, f"pyright 错误 {current} 条，与基线一致"


def load_baseline(path: Path = BASELINE) -> int:
    """读基线错误数；文件缺失或字段坏了都按 0 处理并提示先 --update。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        print(f"[ratchet] 读不到基线 {path.name}，按 0 处理——先跑一次 --update 落基线")
        return 0
    return int(data.get("errorCount", 0))


def write_baseline(count: int, path: Path = BASELINE) -> None:
    """写基线：只记计数与检查面，不记诊断明细（明细属于 CI 日志）。"""
    payload = {
        "errorCount": count,
        "targets": list(TARGETS),
        "note": "只拦新增；收紧基线用 python tools/pyright_ratchet.py --update",
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_pyright() -> dict:
    """跑 pyright 并返回 --outputjson 的完整摘要；跑不起来直接抛。"""
    proc = subprocess.run(
        [sys.executable, "-m", "pyright", "--outputjson", *TARGETS],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=900,
    )
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"pyright 没有输出可解析的 JSON（退出 {proc.returncode}）："
            f"{(proc.stderr or proc.stdout)[:400]}"
        ) from exc


def error_lines(report: dict, limit: int = 40) -> list[str]:
    """把 error 级诊断压成 `path:line  消息` 一行一条。

    先按 severity 过滤再截断：warning 数量远多于 error（可选依赖未装就两条起），
    先切 `[:limit]` 会把 error 明细挤掉，只剩一句「新增 N 条」而无处下手。
    """
    errors = [diag for diag in (report.get("generalDiagnostics") or [])
              if diag.get("severity") == "error"]
    lines: list[str] = []
    for diag in errors[:limit]:
        start = (diag.get("range", {}).get("start") or {}).get("line", 0) + 1
        pos = f"{diag.get('file', '?')}:{start}"
        lines.append(f"{pos}  {' '.join((diag.get('message') or '').split())[:160]}")
    if len(errors) > limit:
        lines.append(f"另有 {len(errors) - limit} 条未打印，完整明细见 pyright 全量输出")
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="pyright 错误计数棘轮：只拦新增错误")
    ap.add_argument("--update", action="store_true", help="用当前计数刷新基线文件")
    ap.add_argument("--json", action="store_true", help="打印 pyright 原始摘要")
    args = ap.parse_args(argv)

    try:
        report = run_pyright()
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"[ratchet] 跑不动 pyright：{exc}")
        return 2

    summary = report.get("summary") or {}
    current = int(summary.get("errorCount", 0))
    if args.json:
        print(json.dumps(summary, ensure_ascii=False))

    if args.update:
        write_baseline(current)
        print(f"[ratchet] 基线已更新：errorCount={current}（检查面 {' '.join(TARGETS)}）")
        return 0

    baseline = load_baseline()
    ok, message = verdict(current, baseline)
    print(f"[ratchet] {message}")
    if not ok:
        for line in error_lines(report):
            print(f"[ratchet] {line}")
        print("[ratchet] 有意放宽请勿改基线，先把新增错误修掉")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
