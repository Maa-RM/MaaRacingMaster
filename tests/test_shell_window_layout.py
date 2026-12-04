# -*- coding: utf-8 -*-
"""窗口尺寸策略（小屏 / 高缩放适配）的合同锁。

**语义基线**：启动尺寸与最小拖拽尺寸都按当前显示器工作区自适应，唯一排序不变式
`下限 ≤ 启动 ≤ 工作区`；工作区 ≥ 基线（1000×700 DIP）时两者都等于基线（大屏零变化），
地板 ≤ 工作区 < 基线时启动按工作区夹取、下限降到地板（留可拖余量），工作区 < 地板时
两者都取工作区。钳制点只有一个：`WM_GETMINMAXINFO`，且不设 `ptMaxTrackSize`。

**分工**：本文件只锁「形态不被改回旧 bug」，不冒充行为验证。行为真值由壳合同探针承担，
它直接链接本仓库的 WindowLayout.cs：

    dotnet run --project apps/MaaRacingMaster.Shell/tools/ShellContractProbe \\
        -c Debug -- sizing

该模式覆盖九组真实 (工作区, 缩放) 加一组退化用例、1080p@100% 正常场景回归、工作区查询
失败的回落，以及数万组参数扫描下的排序不变式。

**空过防护**：每处抽取都锚定具体字面量，规则失效时报错而非静默通过。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SHELL = REPO / "apps" / "MaaRacingMaster.Shell"
LAYOUT = SHELL / "WindowLayout.cs"
MAIN = SHELL / "MainWindow.xaml.cs"
APP_JS = SHELL / "frontend" / "app.js"
PROBE_PROJ = SHELL / "tools" / "ShellContractProbe" / "ShellContractProbe.csproj"


def test_layout_owns_baseline_floor_and_margin():
    """基线、屏幕占比与「拖不小」只住在 WindowLayout，不散回窗口类。"""
    src = LAYOUT.read_text(encoding="utf-8")
    assert "BaselineWidthDips = 1000" in src and "BaselineHeightDips = 700" in src
    assert "ScreenRatio = 0.7" in src
    # 目标 = min(基线, 工作区 × 0.7)，下限与启动同值（拖不小）
    assert "Math.Min(baselineDips, capDips)" in src, "尺寸没有按工作区比例封顶"
    assert "new Sizing(width, height, width, height)" in src, "下限没有等于启动尺寸"
    # 纯函数边界：不得引入 WinRT 类型，否则 net8.0 探针链接源码会编译失败
    for banned in ("Windows.Graphics", "Microsoft.UI", "SizeInt32", "RectInt32"):
        assert banned not in src, f"纯函数引入了窗口类型 {banned}"


def test_window_class_only_transports_sizing():
    """窗口类只搬运 WindowLayout 的结果，不再自带最小尺寸常量，也不做二次乘缩放。"""
    src = MAIN.read_text(encoding="utf-8")
    assert "MinWindowWidth" not in src and "MinWindowHeight" not in src, (
        "窗口类仍保留固定最小尺寸常量"
    )
    assert "WindowLayout.Compute(" in src, "启动期没有按工作区计算尺寸"
    assert "WindowLayout.Fallback(" in src, "工作区取不到时没有回落路径"
    assert "EnsureSizing(hwnd);" in src
    # 启动夹取后必须按系统实际生效的尺寸居中，不能拿请求值算
    assert "var size = AppWindow.Size;" in src, "居中定位没有使用实际生效的尺寸"
    assert "_sizing.IsClamped(GetDpiForWindow(hwnd) / 96.0)" in src, (
        "居中前没有判断是否被工作区压缩（或自己又乘了一次缩放）"
    )


def test_min_track_has_single_source():
    """最小尺寸只由 WM_GETMINMAXINFO 一处写；没有第二份钳制真源，也不设最大化上限。"""
    src = MAIN.read_text(encoding="utf-8")
    assert src.count("ptMinTrackSize.X =") == 1 and src.count("ptMinTrackSize.Y =") == 1, (
        "最小尺寸出现了多处赋值（第二份真源）"
    )
    assert "ptMaxTrackSize = " not in src and "ptMaxTrackSize=" not in src, (
        "不得设最大化上限（最大化只受工作区限制）"
    )
    assert "_sizing.MinTrackWidthPx" in src and "_sizing.MinTrackHeightPx" in src


def test_sizing_cache_invalidated_by_display_changes():
    """工作区可能在 DPI 与窗口位置都不变的情况下改变（RDP 改分辨率、任务栏移动），
    故缓存必须由显示设置消息单独置脏，不能只靠 DPI 与位置变化；运行期只重算下限，
    不替用户改窗口尺寸与位置。"""
    src = MAIN.read_text(encoding="utf-8")
    assert "WM_DISPLAYCHANGE" in src and "WM_SETTINGCHANGE" in src
    assert "SPI_SETWORKAREA" in src
    assert "WM_DPICHANGED" in src
    assert "if (args.DidPositionChange)" in src
    assert "_sizingDirty = true;" in src
    # 自动改窗口尺寸只有三处：方法声明、构造期启动、换屏/拖动结束后的对齐
    assert src.count("ApplyStartupSizing(") == 3, (
        "运行期多出了自动改窗口尺寸的路径"
    )
    # 对齐只在「尺寸不足或越界」时动手：这条判据收在 WindowLayout.Decide（探针逐条锁），
    # 窗口类只负责把当前尺寸喂进去
    assert "WindowLayout.Decide(" in src and "size.Width, size.Height" in src


def test_frontend_scales_from_shell_not_from_viewport():
    """缩放系数由壳层按「窗口 ÷ 设计客户区」算好推给页面：页面自己不从视口推算，
    否则把窗口拉大时元素会跟着变大；浮层定位必须除回缩放系数。"""
    app = APP_JS.read_text(encoding="utf-8")
    assert "window.__maarmUiScale" in app
    assert "msg.type === 'ui-scale'" in app, "前端没有接收壳层推来的缩放系数"
    assert "innerWidth / UI_DESIGN_W" not in app, "前端仍在按视口自己算缩放"
    # 标题栏高度随缩放上报，原生拖动带不能再用固定 52 DIP
    assert "titleBarHeight" in app
    main = MAIN.read_text(encoding="utf-8")
    assert "_titleBarHeightDips" in main and "int top = (int)(_titleBarHeightDips * scale)" in main, (
        "原生拖动带仍写死固定高度"
    )
    assert "PostUiScale(" in main, "壳层没有把缩放系数推给页面"
    # 浮层：读到的矩形是缩放后坐标，写回定位前必须除回。引导里所有「量矩形再摆元素」
    # 都走同一个换算口，避免下次再漏一处（过渡页状态球就漏过一次）
    onboarding = (SHELL / "frontend" / "js" / "onboarding.js").read_text(encoding="utf-8")
    assert "function layoutRect(el)" in onboarding, "首次引导没有统一的缩放归一化入口"
    # 允许的原生矩形读取只有三处：统一换算口、hero 画布自量尺寸、目标是否可见的判空
    assert onboarding.count("getBoundingClientRect()") == 3, (
        "引导里又出现了绕过 layoutRect 直接量矩形的位置（漏换算会偏移）"
    )
    assert "window.innerWidth / z" in onboarding, "引导的布局视口没有按缩放换算"
    about = (SHELL / "frontend" / "js" / "about-update.js").read_text(encoding="utf-8")
    assert "rect.bottom / z" in about and "(window.innerWidth - rect.right) / z" in about, (
        "更新设置弹窗的坐标没有整段按缩放归一化"
    )
    # 最小化时壳层会推 0 倍率：页面必须忽略，不能当成 1
    assert "raw <= 0) return;" in app, "页面把非法倍率（0）当成有效值，小窗还原后会被裁切"
    # 倍率单独变化（不伴随 resize）时，已打开的更新设置弹层要重新贴住入口按钮
    assert "window.addEventListener('maarm:ui-scale', placeUpdateSettings)" in about, (
        "更新设置弹层没有响应倍率变化，换屏后会偏离按钮"
    )
    # 冷启动：构造期推给页面的缩放会丢，页面就绪时必须补推（同一倍率不重复推）
    assert "PostUiScale(WindowNative.GetWindowHandle(this), force: true)" in main, (
        "导航完成后没有补推缩放系数（小屏冷启动会按 1.0 绘制）"
    )
    # 倍率单独变化（不伴随 resize）时，已打开的引导必须重算
    assert "maarm:ui-scale" in app, "倍率变化没有通知浮层"
    assert "window.addEventListener('maarm:ui-scale', schedule)" in onboarding, (
        "引导只监听 resize/scroll，倍率单独变化时遮罩会留在旧坐标系"
    )
    # 工作区：rcWork 是四条边，必须先相减再交给尺寸算式
    assert "info.rcWork.Right - info.rcWork.Left" in main, "工作区宽高没有按左右边界相减"
    # 重新对齐：决策走纯函数（探针逐条锁最大化 / 换屏 / 越界），越界判定用可见边框——
    # GetWindowRect 含一圈隐形缩放边框，最大化窗口和贴边窗口都会「超出」工作区
    assert "WindowLayout.Decide(" in main, "窗口重算没有走统一决策"
    assert "IsZoomed(hwnd)" in main, "最大化窗口在重算时没有被排除（会被目标尺寸缩回来）"
    assert "DwmGetWindowAttribute" in main, "越界判定仍在用含隐形边框的 GetWindowRect"
    assert "if (fit.PostScale || forcePost) PostUiScale(hwnd, requireNormal: forcePost)" in main, (
        "尺寸已达标就提前返回了：换屏后倍率不会按新屏重算，还原后也补不回来"
    )
    assert "ApplyStartupSizing(hwnd, fit.Recenter)" in main, "回收只改了尺寸，没有把越界窗口挪回来"
    # 最小化期间客户区是 0×0：既不重算也不推倍率，还原后补一次
    assert "if (IsIconic(hwnd)) return;" in main, "最小化状态下仍在改窗口/推倍率"
    assert "WindowLayout.DecideUiScaleSend(" in main, "倍率推送没有统一的退化/未就绪/同值判定"
    # 新文档对旧页面收到的倍率一无所知：导航完成时先忘掉已发缓存，再强制补推
    assert "_lastUiScale = -1;" in main, "导航完成后没有清掉上一个文档的倍率缓存"
    assert "PostUiScale(hwnd, requireNormal: forcePost)" in main, (
        "还原补发没有要求窗口已回到普通形态：排队的回调可能读到最大化客户区"
    )
    # 还原有两条路径：普通还原（SIZE_RESTORED）与最小化前已最大化（SIZE_MAXIMIZED）
    assert "SIZE_RESTORED" in main and "SIZE_MAXIMIZED" in main, (
        "还原只接了普通形态：最小化前已最大化的窗口没有补算机会"
    )
    assert "WindowLayout.OnReturnToNormal(" in main, (
        "回到普通窗口时没有区分「沿用现有倍率」与「必须重推」"
    )
    assert "_pageScalePending" in main and "_scaleForNormalWindow" in main, (
        "没有记「页面是否已拿到倍率」与「上次的倍率是否按普通窗口算」"
    )
    # 拖动/缩放进行中不重排（跨屏拖动时 DPI 消息会在松手前到达）
    assert "WM_ENTERSIZEMOVE" in main and "if (!_inSizeMove)" in main, (
        "拖动过程中的显示设置变化没有延后到松手"
    )
    # 换屏判定要同时看工作区与 DPI：改缩放比例时工作区的像素矩形不变
    assert "_lastDpi" in main, "换屏判定只看工作区矩形，漏掉 DPI 变化"
    # 不做重排：样式表里不得出现宽度断点
    css = (SHELL / "frontend" / "style.css").read_text(encoding="utf-8")
    # vh 解析的是缩放前的视口：拿它当「占可见高度几成」的地方必须除回系数
    assert "--maarm-ui-scale" in app, "页面没有把缩放系数暴露给样式表"
    assert "100vh / var(--maarm-ui-scale, 1)" in css, "日志栏高度没有按缩放换算，会留半屏空白"
    assert "max-height: 86vh" not in css and "max-height: 56vh" not in css, (
        "弹窗限高仍按缩放前的 vh 算（小屏上会短掉一截）"
    )
    assert "@media (max-width" not in css, "出现了宽度断点（本方案改为整体缩放，不重排）"


def test_sizing_probe_passes():
    """行为真值：九组配置 + 回归锁 + 不变式扫描全过（有 dotnet 的环境）。"""
    if shutil.which("dotnet") is None:
        import pytest

        pytest.skip("本机无 dotnet；行为真值由合同探针 sizing 模式在开发机验证")
    result = subprocess.run(
        ["dotnet", "run", "--project", str(PROBE_PROJ), "-c", "Debug", "--", "sizing"],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0 and "ALL PASS" in output, (
        "合同探针 sizing 行为断言未全过:\n" + output
    )
    assert output.count("[PASS]") >= 12, "行为断言数量不足以覆盖九组配置与不变式"
