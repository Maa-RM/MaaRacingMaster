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
