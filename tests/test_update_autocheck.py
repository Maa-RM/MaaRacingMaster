# -*- coding: utf-8 -*-
"""应用自动检查更新（后台检查 / 调度 / 并发 / 短预算 / 修订准入）的契约锁。

**为什么单独成文件**：这套行为跨壳层四个部件——协调器的检查事务、进程内调度器、
偏好落盘、原生推送与前端渲染入口；静态锁只钉「入口与形状不被改回」，真实语义
（请求计数、取消时序、预算、锚点）由合同探针 `-- auto` 模式承担，它直连本仓库
的 `UpdateCoordinator.cs` / `UpdateAutoCheck.cs` 与便携源夹具：

    dotnet run --project apps/MaaRacingMaster.Shell/tools/ShellContractProbe \\
        -c Debug -- auto

**空过防护**：每处抽取都锚定具体字面量，规则失效时报错而不是静默通过。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SHELL = REPO / "apps" / "MaaRacingMaster.Shell"
COORD = SHELL / "UpdateCoordinator.cs"
AUTO = SHELL / "UpdateAutoCheck.cs"
PREFS = SHELL / "UpdatePreferences.cs"
RPC = SHELL / "RpcBridge.cs"
MAINWINDOW = SHELL / "MainWindow.xaml.cs"
APP_JS = SHELL / "frontend" / "js" / "about-update.js"
PROBE = SHELL / "tools" / "ShellContractProbe" / "Program.cs"
PROBE_PROJ = SHELL / "tools" / "ShellContractProbe" / "ShellContractProbe.csproj"


def test_preferences_carry_auto_check_without_dropping_other_fields():
    """自动检查开关落盘：老配置缺字段按开启处理；每次保存都保留其他字段
    （设置与提醒标记在不同交互序列里先后写盘，后写的一方不得覆盖另一方）。"""
    prefs = PREFS.read_text(encoding="utf-8")
    assert 'JsonPropertyName("auto_check_enabled")' in prefs, "偏好文件未携带自动检查开关"
    assert "LoadAutoCheck()" in prefs and "SaveAutoCheck(" in prefs
    assert "AutoCheckEnabled ?? true" in prefs, "老配置缺字段时应默认开启"
    saves = prefs.count("AutoCheckEnabled = ")
    assert saves >= 3, "渠道/源、提醒标记、开关三条保存路径都要保留该字段"
    assert prefs.count("DismissedVersion = existing?.DismissedVersion") >= 2, (
        "保存渠道/源或开关时覆盖了提醒标记"
    )


def test_coordinator_merges_inflight_checks_and_guards_actions():
    """检查入口：同世代在途合并（不重复发请求）；下载/忽略带修订号准入；
    切源前进修订号；自动检查不允许 ready。"""
    src = COORD.read_text(encoding="utf-8")
    check = _cs_method(
        src, "public Task<UpdateSnapshot> CheckAsync(UpdateCheckTrigger trigger = UpdateCheckTrigger.Manual)"
    )
    assert "_checkTask is { IsCompleted: false }" in check and "_checkTaskEpoch == _epoch" in check, (
        "同世代在途检查未合并"
    )
    assert "CanRunCheck(trigger)" in check, "检查准入未区分发起方"
    ready = _cs_method(
        src,
        "private bool CanRunCheck(UpdateCheckTrigger trigger)",
    )
    assert "UpdateSnapshot.Ready => trigger == UpdateCheckTrigger.Manual" in ready, (
        "自动检查不得在 ready 时撤掉已下载入口"
    )
    download = _cs_method(src, "public Task<UpdateSnapshot> StartDownloadAsync(long? expectedRevision = null)")
    assert "seen != _revision" in download, "下载未校验玩家看到的修订号"
    switch = _cs_method(src, "private async Task<UpdateSnapshot> SwitchSettingAsync(string? value, bool isChannel)")
    assert "if (changed) _revision++" in switch, "切下载源未前进修订号"
    assert "ResetForNewEpoch()" in switch, "切渠道未清空在途与就绪"


def test_portable_check_uses_cancellable_short_budget():
    """便携检查预算：标记+清单读取绑定检查令牌与单源短预算，取消时不被 catch 吞成源不可达。"""
    src = COORD.read_text(encoding="utf-8")
    checker = _cs_method(src, "private async Task<UpdateSnapshot> DoPortableCheckAsync(CheckIntent intent,")
    assert "CreateLinkedTokenSource(ct)" in checker, "检查预算未绑定检查令牌"
    assert "budget.CancelAfter(_indexTimeout)" in checker, "单源索引预算未生效"
    assert "if (markerAhead) sawUnavailableNewer = true" in checker, "超时源不应误判已是最新"


def test_portable_mirror_reuses_same_target_manifest():
    """镜像回退：只换地址不换发行，按已选定的 tag/版本取清单并核对整包摘要。"""
    src = COORD.read_text(encoding="utf-8")
    stage = _cs_method(src, "private async Task<StagedUpdate> StagePortableAsync(UpdateRelease release,")
    assert "FetchManifestAtAsync(candidate, release.Tag, release.Version" in stage, "镜像未取同目标清单"
    assert "mirror.Full.Sha256, release.Full.Sha256" in stage, "镜像整包摘要未核对"


def test_auto_check_failure_keeps_state_and_manual_failure_reports():
    """自动检查全源失败保留已有目标/相位/错误；手动检查失败才切空闲并报错。"""
    src = COORD.read_text(encoding="utf-8")
    check = _cs_method(
        src,
        "private async Task<UpdateSnapshot> DoPortableCheckAsync(CheckIntent intent,",
    )
    assert "if (trigger == UpdateCheckTrigger.Auto)" in check, "全源失败未区分发起方"
    assert "自动检查全源失败，保留当前状态" in check, "自动失败未保留状态"
    assert "所有更新源均不可达" in check, "手动失败未如实报错"


def test_auto_check_events_and_anchor():
    """自动检查提交成功触发推送回调；计时锚点由检查收尾与忙态跳过共同推进。"""
    src = COORD.read_text(encoding="utf-8")
    assert "public event Action<UpdateSnapshot>? AutoCheckCommitted" in src, "缺少自动结果推送回调"
    assert "public event Action? AutoCheckSettingChanged" in src, "缺少开关变化唤醒回调"
    settled = _cs_method(src, "private void NoteCheckSettled(DateTimeOffset now)")
    assert "_autoAnchorUtc = now" in settled and "_lastCheckCompletedUtc = now" in settled, (
        "检查收尾未推进锚点"
    )
    check = _cs_method(
        src, "public Task<UpdateSnapshot> CheckAsync(UpdateCheckTrigger trigger = UpdateCheckTrigger.Manual)"
    )
    assert "if (trigger == UpdateCheckTrigger.Auto) _autoAnchorUtc = _time.GetUtcNow();" in check, (
        "忙态/不可用时的自动尝试未推进锚点（会立刻重试）"
    )
    delay = _cs_method(src, "public TimeSpan? NextAutoCheckDelay(DateTimeOffset now, TimeSpan interval)")
    assert "if (!_portable || !_autoCheckEnabled) return null" in delay, (
        "非便携运行/关闭时仍会安排检查"
    )
    assert "return TimeSpan.Zero" in delay, "首次检查未立即到期"


def test_scheduler_uses_time_provider_and_token_delay():
    """调度等待用 TimeProvider + 带令牌的 Task.Delay，且能被开关变化打断；
    关窗 Stop 取消在途索引。"""
    src = AUTO.read_text(encoding="utf-8")
    assert "TimeProvider" in src and "Task.Delay(delay, _time, linked.Token)" in src, (
        "调度等待未用可注入时钟/可打断令牌"
    )
    assert "AutoCheckSettingChanged += Wake" in src, "开关变化未唤醒调度"
    assert "CancelPendingCheck()" in src, "停止调度未取消在途索引"
    loop = _cs_method(src, "private async Task LoopAsync(CancellationToken stop)")
    assert "NextAutoCheckDelay" in loop, "循环未按锚点重算到期"


def test_shell_wires_scheduler_push_and_auto_check_preference():
    """主窗：装配调度器并在关窗时停止；订阅自动检查推送；加载/保存自动检查偏好。"""
    mw = MAINWINDOW.read_text(encoding="utf-8")
    assert "LoadAutoCheck()" in mw, "启动未读取自动检查偏好"
    assert "saveAutoCheck: UpdatePreferences.SaveAutoCheck" in mw, "开关未落盘"
    assert "AutoCheckCommitted += PostUpdateSnapshot" in mw, "后台结果未接原生推送"
    assert "_autoCheck = new UpdateAutoCheck(coordinator)" in mw and "_autoCheck.Start()" in mw, (
        "未装配进程内自动检查调度"
    )
    assert "_autoCheck?.Dispose()" in mw, "关窗未停止调度"
    post = _cs_method(mw, "private void PostUpdateSnapshot(UpdateSnapshot snapshot)")
    assert 'type = "update-status"' in post, "推送消息类型不符"
    assert "_windowClosed" in post and "CoreWebView2?.PostWebMessageAsJson" in post, (
        "推送未核对关窗态与 WebView2 可用性"
    )


def test_frontend_subscribes_push_and_switch():
    """前端：初始化前订阅推送并经 renderSnapshot 渲染；开关走宿主动作。"""
    js = APP_JS.read_text(encoding="utf-8")
    assert "maarm.onNativeMessage((msg) =>" in js, "未订阅原生推送"
    assert "msg.type !== 'update-status'" in js, "推送类型不匹配"
    assert "maarm.call('update_set_auto_check', { value })" in js, "开关未接宿主动作"


def test_contract_probe_auto_mode_is_reachable():
    """行为验证链必须存在：探针 auto 模式覆盖调度/并发/预算/锁/修订。"""
    probe = PROBE.read_text(encoding="utf-8")
    assert 'case "auto"' in probe, "合同探针缺 auto 模式"
    body = _cs_method(probe, "private static async Task CheckUpdateAutoCheckAsync()")
    for marker in (
        "NextAutoCheckDelay",
        "IndexRequests",
        "SetIndexDelay",
        "indexTimeout",
        "installRoot",
        "StartDownloadAsync(stale)",
        "AutoCheckCommitted",
        "CancelPendingCheck",
    ):
        assert marker in body, f"auto 行为用例未覆盖 {marker}"
    project = PROBE_PROJ.read_text(encoding="utf-8")
    assert "UpdateAutoCheck.cs" in project, "探针未链接调度器源码"


def test_contract_probe_auto_assertions_actually_pass():
    """有 dotnet 的环境直接跑便携源行为断言；无 dotnet 时明确跳过，
    不把「没跑」伪装成通过。"""
    if shutil.which("dotnet") is None:
        pytest.skip("本机无 dotnet；行为真值由合同探针 auto 模式在开发机验证")
    result = subprocess.run(
        ["dotnet", "run", "--project", str(PROBE_PROJ), "-c", "Debug", "--", "auto"],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=600,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0 and "ALL PASS" in output, (
        "合同探针 auto 行为断言未全过:\n" + output
    )
    assert output.count("[PASS]") >= 25, "行为断言数量不足以覆盖调度/并发/预算/锁/修订"


def test_manifest_signature_gate_replaces_external_anchor():
    """口径：清单必须在解析前通过发布侧签名校验（内置公钥离线验签）；缺失或验签失败
    只降级该来源、全部不行就退手动下载。不再有 GitHub 摘要锚点，两个来源行为统一。"""
    src = COORD.read_text(encoding="utf-8")
    assert 'JsonPropertyName("manual_only")' in src, "快照未暴露手动下载标记"
    assert "string? signingPublicKeyPem" in src, "缺少测试公钥注入接缝"
    assert "UpdateAnchor" not in src, "协调器仍残留 GitHub 摘要锚点"
    checker = _cs_method(src, "private async Task<UpdateSnapshot> DoPortableCheckAsync(CheckIntent intent,")
    assert "FetchManifestAsync(endpoint, marker, budget.Token)" in checker, "取清单未走验签入口"
    assert "catch (UpdateSignatureException ex)" in checker, "验签失败未单独分流"
    assert "ChannelVersionProblem(release.Channel, release.Version)" in checker, "渠道自洽未核"
    assert "manualReason = $\"{endpoint.Name}：{ex.Message}\"" in checker, "验签失败未记录手动下载原因"
    assert "EnterManualOnly(intent, manualVersionText!, manualReason)" in checker, "未落到手动下载态"
    # 自动检查遇签名异常不清掉已确认的目标。
    assert "UpdateCheckTrigger.Auto && _phase == UpdateSnapshot.Available" in checker, (
        "自动检查未保留已确认的可升级目标"
    )
    download = _cs_method(src, "public Task<UpdateSnapshot> StartDownloadAsync(long? expectedRevision = null)")
    assert "_manualOnly ? UpdateSnapshot.ManualOnlyReason" in download, (
        "手动下载态的下载请求未给出明确理由"
    )
    # 标记请求单独短预算：进不了 GitHub 的用户不在第二个来源上白等整源预算。
    assert "MarkerTimeout" in src and "markerCts.CancelAfter(markerBudget)" in checker, (
        "标记请求未使用独立短预算"
    )

    # 取清单先按原始字节验签再解析；.sig 与清单同源、同名加后缀。
    client = (SHELL / "UpdateSourceClient.cs").read_text(encoding="utf-8")
    assert "GetBytesAsync(manifestUri" in client, "清单未按原始字节读取"
    assert "GetBytesAsync(UpdateSourceCatalog.SignatureUri(manifestUri)" in client, "未取同名 .sig"
    assert client.index("UpdateSignature.Verify(manifestBytes, signatureBytes") < client.index(
        "UpdateProtocol.Parse(Encoding.UTF8.GetString(manifestBytes))"
    ), "验签必须在解析 JSON 之前"
    assert '/-/git/raw/master/docs/latest_release.json' in client, "CNB 标记未走原始文件路由"
    assert '"/-/raw/master/docs/latest_release.json"' not in client, "CNB 标记仍在用网页路由"

    # 验签模块：内置生产公钥、64 字节定长 ECDSA P-256 / SHA-256。
    sig = (SHELL / "UpdateSignature.cs").read_text(encoding="utf-8")
    assert "ProductionPublicKeyPem" in sig, "验签模块缺内置公钥"
    assert "IeeeP1363FixedFieldConcatenation" in sig, "签名格式不是定长 P1363"
    assert "SignatureBytes = 64" in sig, "未校验签名长度"
    assert "VerifyData(manifestBytes, sig" in sig, "未按清单原始字节验签"
    assert "UpdateAnchor" not in (SHELL / "UpdateStager.cs").read_text(encoding="utf-8"), (
        "暂存器仍绑定旧锚点"
    )
    assert "UpdateAnchor" not in (SHELL / "UpdateProtocol.cs").read_text(encoding="utf-8"), (
        "协议层仍引用旧锚点"
    )

    # 内置公钥与流水线读取的公钥文件必须一致（两处副本不得漂移）。
    pem = (REPO / "scripts" / "release" / "update_signing_public.pem").read_text(encoding="utf-8")
    for line in (raw_line.strip() for raw_line in pem.splitlines() if raw_line.strip()):
        assert line in sig, f"内置公钥与公钥文件不一致: {line[:16]}…"

    # 发布流水线：签名步骤 + GitHub 四处资产名单 + CNB 同步都包含 .sig。
    rel = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "为更新清单签名" in rel and "secrets.UPDATE_SIGNING_KEY" in rel, "流水线缺签名步骤"
    assert "IeeeP1363FixedFieldConcatenation" in rel, "流水线签名格式与客户端不一致"
    assert rel.count("MaaRacingMaster-$env:VER-update.json.sig") >= 4, (
        "GitHub 资产名单未在四处都包含 .sig"
    )
    assert 'SIG="MaaRacingMaster-${VER}-update.json.sig"' in rel, "CNB 同步未声明签名资产"
    assert 'ASSETS=("$ZIP" "$MODELS" "$UPDATE" "$SIG")' in rel, "CNB 同步未包含签名资产"
    assert 'for f in "${ASSETS[@]:4}"' in rel, "CNB 同步增量下载切片未随签名资产调整"


def test_program_update_has_no_unattended_install_path():
    """安装只有一条路：玩家点「升级」→ update_apply。后台自动检查只检查，不下载、
    不安装；唯一的静默安装命令行属于 WebView2 运行时（用户点「更新运行时」才跑，先验签）。"""
    rpc = RPC.read_text(encoding="utf-8")
    assert '"update_apply" => await coordinator.ApplyAsync(' in rpc, "安装入口不再是 update_apply"
    callers = sorted(
        path.name
        for path in SHELL.glob("*.cs")
        if path.name != "RpcBridge.cs" and "coordinator.ApplyAsync(" in path.read_text(encoding="utf-8")
    )
    assert callers == [], f"存在非用户触发的安装入口: {callers}"
    silent = sorted(
        path.name
        for path in SHELL.glob("*.cs")
        if "/silent /install" in path.read_text(encoding="utf-8")
    )
    assert silent == ["WebView2RuntimeUpdater.cs"], f"静默安装命令行越界: {silent}"
    webview = (SHELL / "WebView2RuntimeUpdater.cs").read_text(encoding="utf-8")
    assert "VerifyAuthenticode(exe, out var signer, out var verifyError)" in webview, (
        "运行时静默安装未先验签"
    )


def _cs_method(src: str, signature: str) -> str:
    start = src.index(signature)
    brace = src.index("{", start)
    depth = 0
    for i in range(brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[brace:i + 1]
    raise AssertionError(f"{signature} 未闭合")
