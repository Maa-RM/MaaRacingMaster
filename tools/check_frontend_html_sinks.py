# -*- coding: utf-8 -*-
"""跑一份 Semgrep 前端 sink 规则，把命中变成可读清单与退出码。

**本地可选检查，不进 CI**（2026-12-14 定）。理由：Semgrep CE 不是仓库依赖，runner 上
也没有；为它新增一份 CI 依赖要连带决定存量站点的标注方式（逐处 `nosemgrep` 还是基线
只报新增），会长期卡住所有 PR。保留这条命令是给本地/改前端时自查用的：
`pipx install semgrep`（或 `pip install semgrep`）之后手动跑，安装方式与命令见
CONTRIBUTING「提交前跑什么」。

**没有 Semgrep 时默认退出 1**——静默放行等于这条检查不存在；只有显式
`--allow-missing` 才降级为跳过（用于本机没装的临时场景）。

用法::

    python tools/check_frontend_html_sinks.py                       # 全量扫，有命中即红
    python tools/check_frontend_html_sinks.py --baseline origin/master
                                                                    # 只报基线之后新增的命中
    python tools/check_frontend_html_sinks.py --allow-missing        # 没装 Semgrep 时跳过

判据：规则见 `tools/semgrep/frontend-html-sinks.yml`；扫描面是壳前端目录。
存量 52 处（13 文件）已人工复核为「静态骨架 / 已过 escHtml / 白名单查表」，
逐处标注 `// nosemgrep: maarm-frontend-html-sink-dynamic` 是可选的美化，不是义务；
没有 CI 兜底时，新增拼接由 review 与 `tests/js/` 的转义用例拦。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RULE = Path(__file__).resolve().parent / "semgrep" / "frontend-html-sinks.yml"
TARGET = REPO / "apps" / "MaaRacingMaster.Shell" / "frontend"


def semgrep_command() -> list[str] | None:
    """优先用 PATH 上的 semgrep；否则试 `python -m semgrep`；都没有返回 None。"""
    exe = shutil.which("semgrep")
    if exe:
        return [exe]
    probe = subprocess.run(
        [sys.executable, "-m", "semgrep", "--version"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if probe.returncode == 0:
        return [sys.executable, "-m", "semgrep"]
    return None


def format_findings(report: dict) -> list[str]:
    """把 Semgrep 的 JSON 结果压成 `path:line  规则  message` 一行一条。"""
    lines: list[str] = []
    for item in report.get("results") or []:
        if item.get("check_id") and item.get("extra", {}).get("is_ignored"):
            continue
        start = (item.get("start") or {}).get("line")
        path = item.get("path") or "?"
        try:
            rel = Path(path).resolve().relative_to(REPO).as_posix()
        except ValueError:
            rel = path
        message = " ".join(str(item.get("extra", {}).get("message", "")).split())
        lines.append(f"{rel}:{start}  {item.get('check_id', '?')}  {message[:120]}")
    return lines


def decide(report: dict) -> int:
    """按 Semgrep 报告给出退出码：2 = 工具没跑全，1 = 有命中，0 = 干净。

    `errors` 非空时结果**不完整**（规则跑挂、文件没解析），此时 `results` 可能是空的。
    把「没扫到」判成「扫干净了」就等于这条闸不存在，所以工具故障优先于命中数。
    """
    if report.get("errors"):
        return 2
    return 1 if report.get("results") else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="跑前端 HTML sink 的 Semgrep 规则")
    ap.add_argument("--baseline", default=None,
                    help="git 引用：只报该引用之后新增的命中（存量大扫用不带）")
    ap.add_argument("--allow-missing", action="store_true",
                    help="没装 Semgrep 时跳过而不是失败（仅限本机临时用）")
    args = ap.parse_args(argv)

    cmd = semgrep_command()
    if cmd is None:
        message = ("[sink] 没找到 Semgrep：这条闸需要 Semgrep CE 独立 CLI"
                   "（`pipx install semgrep` 或 `pip install semgrep`，不进仓依赖）")
        if args.allow_missing:
            print(message + "；按 --allow-missing 跳过，本次视为未覆盖")
            return 0
        print(message + "；拒绝静默放行——装不上就先别把这条闸写进 CI")
        return 1

    run = [*cmd, "--config", str(RULE), "--json", "--quiet", "--no-git-ignore",
           str(TARGET)]
    if args.baseline:
        run += ["--baseline-commit", args.baseline]
    proc = subprocess.run(run, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=600, cwd=str(REPO))
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        print("[sink] Semgrep 输出不是 JSON，按工具故障处理：" + (proc.stderr or "")[:400])
        return 2

    findings = format_findings(report)
    errors = report.get("errors") or []
    for line in findings:
        print("[sink] " + line)
    for err in errors[:5]:
        print("[sink] 规则执行异常：" + json.dumps(err, ensure_ascii=False)[:200])
    suffix = f"（基线 {args.baseline}）" if args.baseline else ""
    code = decide(report)
    if code == 2:
        # 规则跑挂/文件没解析时 results 可能是空的，但这一轮**没覆盖到**那部分代码：
        # 报「无命中」等于拿「没扫到」冒充「扫干净了」。
        print(f"[sink] 规则执行异常 {len(errors)} 条，本次扫描不完整{suffix}，结论无效——"
              "先修规则或排除解析失败的文件再跑")
        return 2
    if code == 1:
        print(f"[sink] 命中 {len(findings)} 条{suffix}——改成 textContent、"
              "或先过 escHtml，确属安全才标 nosemgrep 并写理由")
        return 1
    print(f"[sink] 无动态 sink 命中{suffix}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
