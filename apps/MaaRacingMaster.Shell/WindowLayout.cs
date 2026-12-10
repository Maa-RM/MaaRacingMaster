using System;

namespace MaaRacingMaster.Shell;

/// <summary>
/// 窗口尺寸策略：窗口永远只占工作区的一部分，界面再按窗口等比缩放。
/// <list type="bullet">
/// <item>目标尺寸 = min(设计基线, 工作区 × <see cref="ScreenRatio"/>)（每轴各自算）。</item>
/// <item>大屏（工作区 ≥ 基线 ÷ 0.7）取基线，与改动前完全一致。</item>
/// <item>小屏按 70% 留白，四周都能看到桌面；界面随之缩小，不重排、不出现横向滚动。</item>
/// <item>最小尺寸 = 目标尺寸：拖不窄也拖不矮，但可以拖大（缩放不变，只多显示内容）。</item>
/// </list>
/// 单位口径：入参与返回都是**窗口外框物理像素**（与 <c>AppWindow.Resize</c> /
/// <c>MINMAXINFO</c> 一致）；决策在 DIP 上做，DIP→px 只换算一次。
/// 纯函数、无 WinUI / WinRT 依赖：<c>ShellContractProbe</c> 以 Link 方式链接本文件做合同回归。
/// </summary>
internal static class WindowLayout
{
    /// <summary>设计充足尺寸（DIP）：默认启动尺寸，也是缩放基准（客户区 986×694）。</summary>
    public const int BaselineWidthDips = 1000;
    public const int BaselineHeightDips = 700;

    /// <summary>窗口最多占工作区的比例。70% 让大屏与改动前一致（基线本身约占 48%/63%），
    /// 小屏则必然留出三成桌面——「不挤满屏幕」就是这条。</summary>
    public const double ScreenRatio = 0.7;

    /// <summary>一次算出的四个尺寸，全部为物理像素；下限与目标同值（不许拖小）。</summary>
    public readonly record struct Sizing(
        int StartupWidthPx, int StartupHeightPx, int MinTrackWidthPx, int MinTrackHeightPx)
    {
        /// <summary>是否被工作区压缩（需要按实际尺寸居中）。大屏上恒为 false。</summary>
        public bool IsClamped(double scale) =>
            StartupWidthPx < Px(BaselineWidthDips, scale)
            || StartupHeightPx < Px(BaselineHeightDips, scale);
    }

    /// <summary>重新对齐时要做的三件事：改尺寸、挪位置、刷新倍率。</summary>
    public readonly record struct Fit(bool Resize, bool Recenter, bool PostScale);

    /// <summary>回到普通窗口时要做的两件事：补算对齐、强制重推倍率。</summary>
    public readonly record struct Resume(bool Reconcile, bool ForcePost);

    /// <summary>这一次要不要把倍率推给页面，以及是否只记账等下次。</summary>
    public readonly record struct UiScaleSend(bool Send, bool Pending);

    /// <summary>客户区低于这个边长的像素数就没法量了（最小化时是 0×0）。</summary>
    private const int MinClientPx = 64;

    /// <summary>
    /// 倍率推送判定。三种「先别发」的情况都只记账（<see cref="UiScaleSend.Pending"/>），等条件具备再补：
    /// 客户区退化（最小化是 0×0）、页面未就绪、补发时窗口还不普通（还原回调可能排在窗口又变最大化之后）。
    /// 同值不重复发送——但页面每次装载要带 force 强制发一次：新文档对旧页面拿到的倍率一无所知，
    /// 缓存只代表上一个文档。
    /// </summary>
    public static UiScaleSend DecideUiScaleSend(int clientWidthPx, int clientHeightPx,
                                                bool pageReady, bool windowNormal,
                                                bool force, bool requireNormal,
                                                double value, double lastSent)
    {
        if (clientWidthPx < MinClientPx || clientHeightPx < MinClientPx)
            return new UiScaleSend(false, true);
        if (requireNormal && !windowNormal) return new UiScaleSend(false, true);
        if (!force && Math.Abs(value - lastSent) < 0.0005) return new UiScaleSend(false, false);
        if (!pageReady) return new UiScaleSend(false, true);
        return new UiScaleSend(true, false);
    }

    /// <summary>
    /// 页面上的倍率是否需要重新对齐到普通窗口：页面还没拿到过（装载时窗口不可用），
    /// 或上次推的是最大化/最小化时的几何。
    /// </summary>
    public static bool ScaleNeedsResync(bool pageScalePending, bool scaleForNormalWindow)
        => pageScalePending || !scaleForNormalWindow;

    /// <summary>
    /// 回到普通窗口（从最大化/最小化还原）时的判定。
    /// 同屏手动拉大之后只是最小化/最大化再还原：页面上的倍率就是用户该看到的那份，不能重推——
    /// 按更大的客户区重算会把字号放大。只有两种情况要重推：页面还没拿到过倍率（装载时窗口不可用），
    /// 或上次推的是最大化/最小化时的几何（客户区不代表普通窗口）。
    /// </summary>
    public static Resume OnReturnToNormal(bool leftNormalState, bool pageScalePending, bool scaleForNormalWindow)
        => new(leftNormalState || pageScalePending, ScaleNeedsResync(pageScalePending, scaleForNormalWindow));

    /// <summary>
    /// 重新对齐的决策（换屏 / 改分辨率 / 拖动结束）。三条分支各有明确来源：
    /// <list type="bullet">
    /// <item>最大化：尺寸与位置归系统按（新）工作区决定，不动；倍率只在换屏时刷新
    /// （最大化本身不改倍率——那只是多显示内容，元素不放大）。</item>
    /// <item>尺寸达标且（在工作区内或未换屏）：不动——同屏把窗口拉大不放大元素，只多显示内容；
    /// 同屏把窗口移到屏幕边缘（部分出界）保留用户落点，不重置回中心；
    /// 换屏后窗口尺寸已达标也要刷新倍率，否则小屏的倍率会被带到大屏。</item>
    /// <item>尺寸不足，或换屏/改分辨率后伸出新工作区：按目标尺寸收回；被压缩（MINMAXINFO 抬高了请求值）
    /// 或换屏后在界外时按实际生效尺寸居中。</item>
    /// </list>
    /// </summary>
    public static Fit Decide(Sizing sizing, int windowWidthPx, int windowHeightPx,
                             bool outsideWorkArea, bool maximized, bool screenChanged, bool clamped)
    {
        if (maximized) return new Fit(false, false, screenChanged);
        var tooSmall = windowWidthPx < sizing.StartupWidthPx
                    || windowHeightPx < sizing.StartupHeightPx;
        // 同屏下用户把窗口拖到屏幕边缘（部分超出工作区）是正常操作，只有换屏/改分辨率后越界才收回居中
        var pullBack = outsideWorkArea && screenChanged;
        if (!tooSmall && !pullBack) return new Fit(false, false, screenChanged);
        return new Fit(true, clamped || pullBack, true);
    }

    /// <summary>取不到工作区时的回落：基线尺寸同时作启动与下限（即改动前的行为）。</summary>
    public static Sizing Fallback(double scale)
    {
        if (!(scale > 0)) scale = 1.0;
        var width = Px(BaselineWidthDips, scale);
        var height = Px(BaselineHeightDips, scale);
        return new Sizing(width, height, width, height);
    }

    /// <summary>按工作区（物理像素）与缩放比算尺寸。工作区或缩放无效时回落基线。</summary>
    public static Sizing Compute(int workAreaWidthPx, int workAreaHeightPx, double scale)
    {
        if (!(scale > 0) || workAreaWidthPx <= 0 || workAreaHeightPx <= 0)
            return Fallback(scale);

        var width = Axis(workAreaWidthPx, scale, BaselineWidthDips);
        var height = Axis(workAreaHeightPx, scale, BaselineHeightDips);
        return new Sizing(width, height, width, height);
    }

    /// <summary>单轴：目标 = min(基线, 工作区 × 0.7)，取整到 DIP，再换算一次像素。</summary>
    private static int Axis(int workPx, double scale, int baselineDips)
    {
        var capDips = (int)Math.Round(workPx / scale * ScreenRatio, MidpointRounding.AwayFromZero);
        return Px(Math.Min(baselineDips, capDips), scale);
    }

    /// <summary>DIP→物理像素：全仓唯一的换算点，四舍五入（与系统按 DPI 缩放窗口的口径一致）。</summary>
    private static int Px(int dips, double scale)
        => (int)Math.Round(dips * scale, MidpointRounding.AwayFromZero);
}
