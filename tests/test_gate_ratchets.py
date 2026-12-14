# -*- coding: utf-8 -*-
"""类型检查棘轮与前端 sink 规则的闸门契约。

两条闸都属于「只拦新增」：`tools/pyright_ratchet.py` 用错误计数比基线，
`tools/check_frontend_html_sinks.py` 用 Semgrep 的 `--baseline-commit`。这里锁三件事：
基线文件与检查面一致、判定口径（只拦新增）不被改宽、工具缺席时不会静默变绿。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tools import check_frontend_html_sinks as sinks
from tools import pyright_ratchet as ratchet

REPO = Path(__file__).resolve().parent.parent


def test_ratchet_allows_equal_and_lower_counts():
    ok, message = ratchet.verdict(0, 0)
    assert ok and "一致" in message
    ok, message = ratchet.verdict(3, 5)
    assert ok and "--update" in message, "低于基线时要提示可以收紧"


def test_ratchet_blocks_only_new_errors():
    ok, message = ratchet.verdict(6, 5)
    assert not ok and "新增 1 条" in message


def test_baseline_file_matches_checked_surface():
    data = json.loads(ratchet.BASELINE.read_text(encoding="utf-8"))
    assert tuple(data["targets"]) == ratchet.TARGETS, "基线文件的检查面与脚本不一致"
    assert isinstance(data["errorCount"], int) and data["errorCount"] >= 0


def test_missing_baseline_is_treated_as_zero(tmp_path):
    missing = tmp_path / "nope.json"
    assert ratchet.load_baseline(missing) == 0
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    assert ratchet.load_baseline(broken) == 0


def test_baseline_roundtrip(tmp_path):
    target = tmp_path / "baseline.json"
    ratchet.write_baseline(4, target)
    assert ratchet.load_baseline(target) == 4


def test_sink_rule_covers_all_four_sinks():
    """规则文件必须四个 sink 全覆盖，且保留 nosemgrep 之外的显式豁免口径。"""
    text = sinks.RULE.read_text(encoding="utf-8")
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink in text, f"规则漏了 {sink}"
    assert "maarm-frontend-html-sink-dynamic" in text
    assert "nosemgrep" in text, "规则要写清人工复核后的豁免写法"


def test_sink_runner_never_passes_silently_without_semgrep(monkeypatch):
    """没有 Semgrep 时必须红；只有显式 --allow-missing 才降级为跳过。"""
    monkeypatch.setattr(sinks, "semgrep_command", lambda: None)
    assert sinks.main([]) == 1, "工具缺席时静默放行等于没有这条闸"
    assert sinks.main(["--allow-missing"]) == 0


def test_sink_findings_are_repo_relative_and_readable():
    report = {
        "results": [{
            "check_id": "maarm-frontend-html-sink-dynamic",
            "path": str(sinks.TARGET / "js" / "app.js"),
            "start": {"line": 12},
            "extra": {"message": "动态内容进入 HTML sink。"},
        }],
        "errors": [],
    }
    lines = sinks.format_findings(report)
    assert lines == ["apps/MaaRacingMaster.Shell/frontend/js/app.js:12  "
                     "maarm-frontend-html-sink-dynamic  动态内容进入 HTML sink。"]


@pytest.mark.parametrize("tool", ["tools/pyright_ratchet.py",
                                  "tools/check_frontend_html_sinks.py"])
def test_tools_are_runnable_as_scripts(tool):
    """两个脚本都要能 `python <script> --help` 跑起来（argparse 不自爆）。"""
    proc = subprocess.run([sys.executable, str(REPO / tool), "--help"],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    assert proc.returncode == 0, proc.stderr[-400:]
    assert "usage" in (proc.stdout + proc.stderr).lower()


def _diag(severity: str, message: str, line: int = 0) -> dict:
    return {"severity": severity, "file": "tools/x.py",
            "message": message, "range": {"start": {"line": line}}}


def test_ratchet_prints_errors_even_when_warnings_come_first():
    """warning 往往比 error 多得多（可选依赖没装就两条起）：按原始顺序先切 40 条，
    会把 error 明细一条不剩地挤掉，CI 只剩「新增 N 条」而无处下手。"""
    report = {"generalDiagnostics": [_diag("warning", f"w{i}") for i in range(60)]
              + [_diag("error", "未定义的名称 usage", 7)]}
    lines = ratchet.error_lines(report)
    assert len(lines) == 1, f"error 明细被 warning 挤掉了: {lines}"
    assert "未定义的名称" in lines[0] and lines[0].startswith("tools/x.py:8"), lines


def test_ratchet_says_how_many_errors_were_cut():
    report = {"generalDiagnostics": [_diag("error", f"e{i}") for i in range(45)]}
    lines = ratchet.error_lines(report, limit=40)
    assert len(lines) == 41 and "另有 5 条未打印" in lines[-1], lines[-1]


def test_sink_tool_errors_beat_an_empty_result_set():
    """规则跑挂时 results 可能是空的：报「无命中」等于拿「没扫到」冒充「扫干净了」。"""
    assert sinks.decide({"results": [], "errors": []}) == 0
    assert sinks.decide({"results": [], "errors": [{"message": "rule crashed"}]}) == 2
    assert sinks.decide({"results": [{"check_id": "x"}], "errors": []}) == 1


def test_sink_scan_runs_from_repo_root(monkeypatch):
    """`--baseline-commit origin/master` 由 git 在当前工作目录解析：子进程不钉
    cwd=REPO 时，从别处调用会把基线解析到另一个仓库（或直接失败）。"""
    captured: dict = {}

    class FakeProc:
        stdout = '{"results": [], "errors": []}'
        stderr = ""

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(sinks, "semgrep_command", lambda: ["semgrep"])
    monkeypatch.setattr(sinks.subprocess, "run", fake_run)
    assert sinks.main(["--baseline", "origin/master"]) == 0
    assert captured.get("cwd") == str(REPO), "Semgrep 子进程未在仓库根下运行"
