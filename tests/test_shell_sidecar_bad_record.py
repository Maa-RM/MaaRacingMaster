# -*- coding: utf-8 -*-
"""侧车读流的单条坏记录容错（P0-3）的行为真值。

`PythonSidecar` 是壳内唯一 stdout 读流：一条应答读坏了，只能哑掉它自己。旧实现只
捕 `JsonException`，缺 `id` / 缺 `ok` / 类型不符抛的是 `KeyNotFoundException` /
`InvalidOperationException`，会一路冒到读循环兜底，`finally` 里把**所有在途请求**
一起判成 `BackendDisconnectedException`，而后端其实好好的。

行为真值由壳合同探针承担（它 Link 正式 `PythonSidecar.cs`，断言永远针对当前实现）：

    dotnet run --project apps/MaaRacingMaster.Shell/tools/ShellContractProbe \\
        -c Debug -- sidecar --python <解释器>

探针的 ④ 组用例：坏记录之前的请求正常返回、缺 `ok` 只判本请求失败、缺 `id` 与
`id` 类型不符被丢弃、坏记录之后后续请求仍有应答、后端进程未被判死。
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PROBE_PROJ = REPO / "apps" / "MaaRacingMaster.Shell" / "tools" / "ShellContractProbe" / "ShellContractProbe.csproj"
SIDECAR = REPO / "apps" / "MaaRacingMaster.Shell" / "PythonSidecar.cs"


def test_bad_record_diagnostics_land_in_shell_log():
    """GUI 没有控制台：坏记录的诊断必须走 ShellLog 落 logs/shell.log。
    只写 Console.Error 等于把「哪条应答被丢了」写进黑洞，出了问题无从核对。"""
    src = SIDECAR.read_text(encoding="utf-8")
    assert src.count("ShellLog.Append(") >= 2, "坏记录/读流异常的诊断未走 ShellLog"
    lines = src.splitlines()
    for phrase in ("response 缺 id 或 id 非数字", "malformed stdout line ignored"):
        index = next((i for i, ln in enumerate(lines) if phrase in ln), None)
        assert index is not None, f"诊断文案不见了: {phrase}"
        # 允许「ShellLog.Append(」与消息分两行写（长行折行是常态），但不许写 Console.Error。
        window = " ".join(lines[max(0, index - 1):index + 1])
        assert "ShellLog.Append" in window, f"「{phrase}」没有走 ShellLog"
        assert "Console.Error" not in window, f"「{phrase}」仍只写控制台"


def test_sidecar_tolerates_single_bad_record():
    """一条坏应答不得带走整条读流（缺字段 / 类型不符都要能跳过并继续）。"""
    if sys.platform != "win32":
        pytest.skip("壳工程是 net8.0-windows（WindowsAppSDK），Linux runner 上编不过；"
                    "行为真值由合同探针 sidecar 模式在 Windows 侧验证")
    if shutil.which("dotnet") is None:
        pytest.skip("本机无 dotnet；行为真值由合同探针 sidecar 模式在开发机验证")
    result = subprocess.run(
        ["dotnet", "run", "--project", str(PROBE_PROJ), "-c", "Debug", "--",
         "sidecar", "--python", sys.executable],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0 and "ALL PASS" in output, (
        "侧车读流合同探针未全过:\n" + output
    )
    assert "[PASS] 坏记录容错 → 缺 ok 的应答只判本请求失败（非断连）" in output, (
        "缺 ok 的用例没有跑到:\n" + output
    )
    assert "[PASS] 坏记录容错 → 坏记录之后后续请求仍有应答" in output, (
        "坏记录之后的存活用例没有跑到:\n" + output
    )
