# -*- coding: utf-8 -*-
"""任务栏进度（TaskbarProgress）回归锁。

回归背景：TBPFLAG 常量在 Windows 中定义为 NOPROGRESS=0、INDETERMINATE=1、NORMAL=2。
此前源码误把 TBPF_INDETERMINATE 写成 0x2（实为 NORMAL），且从未调用 SetProgressValue，
导致轮次开始时 Explorer 收到「0% 宽度的正常进度」，任务栏上只显示普通运行下划线、不画绿条。
同时任务栏失败诊断曾写入 GUI 不可见的 Console.Error，报错被吞进黑洞。

行为真值由壳合同探针 taskbar 模式承担（直接链接正式 TaskbarProgress.cs 并执行调用链）：

    dotnet run --project apps/MaaRacingMaster.Shell/tools/ShellContractProbe -c Debug -- taskbar
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SHELL = REPO / "apps" / "MaaRacingMaster.Shell"
TASKBAR_CS = SHELL / "TaskbarProgress.cs"
MAIN_CS = SHELL / "MainWindow.xaml.cs"
PROBE_PROJ = SHELL / "tools" / "ShellContractProbe" / "ShellContractProbe.csproj"


def test_tbflag_constants_match_windows_values():
    """常量值必须与 Windows TBPFLAG 定义一致（INDETERMINATE=1、NOPROGRESS=0）。"""
    src = TASKBAR_CS.read_text(encoding="utf-8")
    values = dict(re.findall(r"const\s+int\s+(TBPF_\w+)\s*=\s*(0x[0-9A-Fa-f]+)\s*;", src))
    assert values, "未在 TaskbarProgress.cs 中找到 TBPF 常量定义"
    assert int(values["TBPF_INDETERMINATE"], 16) == 0x1, (
        f"TBPF_INDETERMINATE 应为 0x1（不确定流动进度），实际为 {values['TBPF_INDETERMINATE']}"
    )
    assert int(values["TBPF_NOPROGRESS"], 16) == 0x0


def test_taskbar_diagnostics_use_shell_log_and_lifecycle_clears():
    """诊断落 shell.log（GUI 无控制台）；开始、结束、后端退出与关窗四个迁移仍接好。"""
    src = TASKBAR_CS.read_text(encoding="utf-8")
    assert "Console.Error" not in src, "TaskbarProgress 仍向无控制台的 stderr 写诊断"
    assert src.count("ShellLog.Append(") >= 2, "初始化失败与单次设置失败诊断都应走 ShellLog"

    main = MAIN_CS.read_text(encoding="utf-8")
    assert "_taskbar?.SetRunning();" in main
    # 轮次结束、后端退出、进入关窗（EnterClosing）三处主动熄灭
    assert main.count("_taskbar?.Clear();") >= 3


def test_taskbar_contract_probe():
    """驱动正式源码探针验证常量与调用链，并核对关键断言未被跳过。"""
    if sys.platform != "win32":
        pytest.skip("Windows Shell 合同探针仅在 Windows 侧运行")
    if shutil.which("dotnet") is None:
        pytest.skip("本机无 dotnet")

    result = subprocess.run(
        ["dotnet", "run", "--project", str(PROBE_PROJ), "-c", "Debug", "--", "taskbar"],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0 and "ALL PASS" in output, (
        "任务栏进度合同探针未全过:\n" + output
    )
    for expected in (
        "[PASS] TBPF_INDETERMINATE 常量值符合 Windows TBPFLAG",
        "[PASS] TaskbarProgress SetRunning / Clear / Dispose 调用链正常执行",
    ):
        assert expected in output, f"关键用例未跑到:\n{output}"
