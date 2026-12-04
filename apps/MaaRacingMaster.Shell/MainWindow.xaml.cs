using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Threading.Tasks;
using Microsoft.UI.Input;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.Web.WebView2.Core;
using Windows.Graphics;
using WinRT.Interop;

namespace MaaRacingMaster.Shell;

/// <summary>
/// MaaRM 正式 shell —— 唯一 GUI。职责边界：窗口 + sidecar 生命周期 + 消息转发。
/// 业务（Controller）完全在 Python sidecar，本类不承载任何业务逻辑。
/// </summary>
public sealed partial class MainWindow : Window
{
    // 尺寸策略常量与算式住 WindowLayout：基线 1000×700 DIP（设计充足尺寸）、
    // 地板 900×480、工作区四边留白 16 DIP；本类只搬运结果。

    // 首次预热遮罩的旁路信息：标记写回时要用同一个目录与运行时版本
    private string? _warmupUdf;
    private string? _warmupRuntimeVersion;

    /// <summary>壳版本戳：进入预热标记，程序更新后自动重新预热一次。</summary>
    private static string ShellVersionStamp()
    {
        var asm = typeof(MainWindow).Assembly;
        var info = asm.GetCustomAttribute<System.Reflection.AssemblyInformationalVersionAttribute>();
        if (info is not null && !string.IsNullOrWhiteSpace(info.InformationalVersion))
            return info.InformationalVersion;
        return asm.GetName().Version?.ToString() ?? "unknown";
    }

    /// <summary>读安装树内随包的更新源配置（壳 exe 同目录 update-source.txt，发行时写入）。
    /// 缺失/空白 = 来源未配置（协调器诚实返回不可用）；文件随程序目录整体替换，受信任。</summary>
    private static string? ReadUpdateSourceFile()
    {
        try
        {
            var path = Path.Combine(AppContext.BaseDirectory, "update-source.txt");
            if (!File.Exists(path)) return null;
            var value = File.ReadAllText(path).Trim();
            return value.Length == 0 ? null : value;
        }
        catch (Exception ex)
        {
            ShellLog.Append($"[update] 更新源配置读取失败（按未配置处理）: {ex.Message}");
            return null;
        }
    }

    /// <summary>提交进入替换相位（applying）后的计划内关窗：给前端一帧渲染
    /// 「即将关闭」提示，再走正常关窗收尾（侧车已退出，收尾幂等）。
    /// 与异常关闭的区分：本路径先置关窗态，Update.exe 重启属预期行为。</summary>
    private void ScheduleApplyShutdown()
    {
        if (_roundState == RoundState.Closing) return;
        EnterClosing();
        if (_closeScheduled) return;
        _closeScheduled = true;
        var dispatcher = DispatcherQueue;
        _ = Task.Run(async () =>
        {
            await Task.Delay(TimeSpan.FromSeconds(1.5));
            dispatcher.TryEnqueue(() =>
            {
                try
                {
                    if (!_windowClosed) Close();
                }
                catch (Exception ex)
                {
                    Console.Error.WriteLine($"[shell] 升级关窗失败: {ex.Message}");
                }
            });
        });
        ShellLog.Append("[update] 提交已进入替换相位，壳计划内关闭");
    }

    /// <summary>计划内重启：留一帧让前端显示「正在重启」，再走正常关窗收尾；
    /// 等待进程在我们退出后才拉起新实例，互斥体与 WebView2 目录都不会撞。</summary>
    private void ScheduleRestartShutdown()
    {
        if (_roundState == RoundState.Closing) return;
        EnterClosing();
        if (_closeScheduled) return;
        _closeScheduled = true;
        var dispatcher = DispatcherQueue;
        _ = Task.Run(async () =>
        {
            await Task.Delay(TimeSpan.FromMilliseconds(600));
            dispatcher.TryEnqueue(() =>
            {
                try
                {
                    if (!_windowClosed) Close();
                }
                catch (Exception ex)
                {
                    Console.Error.WriteLine($"[shell] 重启关窗失败: {ex.Message}");
                }
            });
        });
        ShellLog.Append("[restart] 壳计划内关闭，等待新实例接管");
    }

    /// <summary>提交闸门：后端原子冻结 → 有界退出确认。
    /// 任一步失败负责解冻并返回原因（协调器据此放弃提交、状态回 ready）；
    /// 全部通过返回 null（可交更新器）。解冻失败只留日志：后端已断开时冻结随进程消亡。</summary>
    private async Task<string?> PrepareForUpdateAsync()
    {
        var sidecar = _sidecar;
        if (sidecar is null)
            return "后端不可用，无法进入升级准备";
        try
        {
            await sidecar.CallAsync("prepare_update", null, TimeSpan.FromSeconds(10));
        }
        catch (Exception ex)
        {
            return $"升级准备被拒绝: {ex.Message}";
        }
        try
        {
            var shutdown = await Task.Run(() => sidecar.ShutdownAsync(TimeSpan.FromSeconds(3)));
            if (!shutdown.ConfirmedExit)
            {
                await TryUnfreezeAsync(sidecar);
                ShellLog.Append("[update] 后端未在时限内退出，放弃提交（已解冻，保留可继续使用的旧版）");
                return "后端未在时限内退出，已放弃提交（保留可继续使用的旧版）";
            }
            return null;
        }
        catch (Exception ex)
        {
            await TryUnfreezeAsync(sidecar);
            ShellLog.Append($"[update] 升级准备异常: {ex.Message}（已解冻）");
            return $"升级准备失败: {ex.Message}";
        }
    }

    private static async Task TryUnfreezeAsync(PythonSidecar sidecar)
    {
        try
        {
            await sidecar.CallAsync("cancel_update_freeze", null, TimeSpan.FromSeconds(5));
        }
        catch
        {
            // 后端已断开：冻结随进程消亡，无需解冻
        }
    }

    /// <summary>创建并接线上业务后端：启动清场 → 解释器选择（发布版随包 runtime 优先，
    /// 开发模式回退 .venv）→ 事件接线（轮次/退出）→ RPC 绑定。启动与交接失败恢复共用；
    /// 失败返回 null（调用方自行降级，前端显示后端不可用）。</summary>
    private PythonSidecar? CreateSidecar(string projectRoot)
    {
        // 启动清场：上一会话异常退出可能遗留侧车（正忙未到 EOF 自退窗口），先清理
        // 本应用根内的遗留进程再启动新侧车（只动本应用根，扫描失败不阻断启动）
        var cleaned = PythonSidecar.CleanupLeftovers(projectRoot);
        if (cleaned > 0)
            Console.Error.WriteLine($"[shell] 启动清场：清理遗留侧车 {cleaned} 个");
        var releasePython = Path.Combine(projectRoot, "runtime", "python", "python.exe");
        var pythonExe = File.Exists(releasePython)
            ? releasePython
            : Path.Combine(projectRoot, ".venv", "Scripts", "python.exe");
        try
        {
            var sidecar = new PythonSidecar(pythonExe, "-u -m maaracing_master.core.sidecar", projectRoot);
            // 轮次开始/结束 → 任务栏与通知；自动退出 → 延迟关窗；EOF → 后端死亡提示
            sidecar.SidecarEvent += OnSidecarEvent;
            sidecar.BackendExited += OnBackendExited;
            // RPC 转发层绑定后端：主窗口与 PEEP 悬浮窗共用（回发按 sender 定位）
            RpcBridge.Attach(sidecar);
            return sidecar;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[shell] sidecar 启动失败: {ex.Message}");
            return null;
        }
    }

    /// <summary>后端就绪探测：业务后端有应答才算这次试启动可用（升级回执的必要条件）。</summary>
    private async Task ProbeBackendReadyAsync()
    {
        var sidecar = _sidecar;
        if (sidecar is null) return;
        try
        {
            await sidecar.CallAsync("get_status", null, TimeSpan.FromSeconds(10))
                .ConfigureAwait(false);
            _backendReady = true;
            DispatcherQueue.TryEnqueue(TryAckHealth);
        }
        catch (Exception ex)
        {
            ShellLog.Append($"[update] 后端就绪探测失败，不写升级健康回执: {ex.Message}");
        }
    }

    private void TryAckHealth()
    {
        if (!_pageReady || !_backendReady) return;
        var version = ShellVersionStamp().Split('+')[0];
        var ack = UpdateLauncher.AckHealthIfPending(version);
        // 回执没写出去 = 启动器会回滚：此时绝不能推进已装清单基线。
        if (ack.Pending && !ack.Written) return;
        // 确认成功后才消费交接记录，把新清单转成下一次安装的差异基线。
        UpdateLauncher.CaptureStartupReport(version);
    }

    /// <summary>交接失败恢复（升级闸门通过后后端已确认退出）：重启后端让旧版本立即可用，
    /// 业务查询与重试升级都恢复。成功返回 true；失败返回 false（协调器据此把提示改为
    /// 「请重启应用」，不谎称旧版可继续使用）。</summary>
    private async Task<bool> RestartSidecarAfterHandoffFailureAsync()
    {
        await Task.CompletedTask; // 保持异步签名与恢复委托一致（重启本身是同步启动）
        try
        {
            var old = _sidecar;
            if (old is not null)
            {
                try { old.Dispose(); }
                catch { /* 进程已退出：仅句柄清理 */ }
                _sidecar = null;
            }
            var projectRoot = ResolveRepoRoot();
            if (projectRoot is null)
                return false;
            var sidecar = CreateSidecar(projectRoot);
            if (sidecar is null)
                return false;
            _sidecar = sidecar;
            ShellLog.Append("[update] 交接失败已重启后端，旧版本可继续使用");
            return true;
        }
        catch (Exception ex)
        {
            ShellLog.Append($"[update] 交接失败后重启后端失败: {ex.Message}");
            return false;
        }
    }

    /// <summary>
    /// 定位仓库根 / AppRoot（含 pyproject.toml 的目录，发布版为安装根）。
    /// 解析单一真源在 AppRootResolver（Program 启动前检查与这里共用；进程内缓存，
    /// 启动期只解析一次）：按「--app-root 参数 > MaaRM_APP_ROOT 环境变量 > 向上探测」解析。
    /// 找不到返回 null。
    /// </summary>
    private static string? ResolveRepoRoot()
        => AppRootResolver.Resolve(
            Environment.GetCommandLineArgs(),
            Environment.GetEnvironmentVariable("MaaRM_APP_ROOT"),
            AppContext.BaseDirectory).Root;

    /// <summary>
    /// 从仓库根向上查找指定相对路径的资源文件（sidecar / venv 等一律以仓库根为锚）。
    /// 找不到返回 null，调用方自行决定是否降级。
    /// </summary>
    private static string? ResolveRepoAssetPath(params string[] relativeSegments)
    {
        var root = ResolveRepoRoot();
        if (root is null)
            return null;
        var candidate = Path.Combine(new[] { root }.Concat(relativeSegments).ToArray());
        return File.Exists(candidate) ? candidate : null;
    }

    private PythonSidecar? _sidecar; // 交接失败恢复会整实例替换（非只读）

    /// <summary>壳侧轮次状态：轮次事件的亮灭/通知只以这四态为准。</summary>
    private enum RoundState
    {
        NoRound,   // 本进程还没跑过轮次
        Running,   // 已收到轮次开始、未收到轮次结束
        Settled,   // 已收到轮次结束
        Closing,   // 已进入关窗或主动关停（全局压制通知与任务栏）
    }

    private RoundState _roundState = RoundState.NoRound;
    private bool _closeScheduled;
    private bool _windowClosed;
    private TaskbarProgress? _taskbar;
    private UpdateAutoCheck? _autoCheck;

    // 升级后「试启动」判据：主页面导航成功 + 后端第一次应答成功，两者齐了才向启动器
    // 回执。只有页面渲染不代表程序可用——白页或后端崩掉时回执会让启动器删掉旧版备份。
    private bool _pageReady;
    private bool _backendReady;

    // 窗口过程钩子（Win32 subclass）：钳制最小尺寸，并监听需要重算尺寸策略的系统消息
    private const int WM_SIZE = 0x0005;
    private const int WM_GETMINMAXINFO = 0x0024;
    private const int WM_SETTINGCHANGE = 0x001A;
    private const int WM_DISPLAYCHANGE = 0x007E;
    private const int WM_DPICHANGED = 0x02E0;
    private const int WM_ENTERSIZEMOVE = 0x0231;
    private const int WM_EXITSIZEMOVE = 0x0232;
    private const int SPI_SETWORKAREA = 0x002F;
    private const int SIZE_RESTORED = 0;
    private const int SIZE_MINIMIZED = 1;
    private const int SIZE_MAXIMIZED = 2;
    private const int GWLP_WNDPROC = -4;
    private readonly WndProcDelegate _wndProcHook;
    private readonly IntPtr _oldWndProc;

    // 尺寸策略缓存：工作区查询是 WinRT 调用，不能每条 WM_GETMINMAXINFO 都走一遍；
    // 只在 DPI 变化、窗口换显示器、显示设置（分辨率 / 任务栏）变化时置脏重算。
    private WindowLayout.Sizing _sizing;
    private bool _sizingDirty = true;
    private RectInt32 _workArea;
    private bool _hasWorkArea;
    // 上一次对齐用的工作区与 DPI：用于识别「换了屏 / 改了分辨率 / 换了缩放」——此时把界面
    // 倍率按新屏重算，而同屏手动拉大仍保持原倍率（元素不放大，只多显示内容）。
    // DPI 单独记：改缩放比例时工作区的物理像素矩形不变，只看矩形会漏掉这类换屏。
    private RectInt32 _lastWorkArea;
    private bool _hasLastWorkArea;
    private uint _lastDpi;
    // 拖动 / 缩放循环中：此时改尺寸或挪位置会把窗口从鼠标底下挪走，
    // 显示设置变化先记账，松手（WM_EXITSIZEMOVE）后再对齐。
    private bool _inSizeMove;
    // 上次推给页面的倍率：同一倍率只在页面就绪时补推一次，其余重复推送直接跳过
    private double _lastUiScale = -1;
    // 页面还没拿到过倍率（装载时窗口不可用 / 客户区退化）：回到普通形态时必须强制补推
    private bool _pageScalePending;
    // 上次推的倍率是不是按普通窗口的客户区算的：最大化/最小化期间的几何不代表普通窗口
    private bool _scaleForNormalWindow = true;
    // 窗口状态：最小化时客户区是 0×0、最大化时客户区铺满，两者都不代表普通窗口的尺寸。
    // 期间收到的显示设置变化只能等回到普通形态再补算，否则倍率会按 0 或最大化后的尺寸算。
    private bool _wasMinimized;
    private bool _awayFromNormal;
    // 标题栏可见高度（DIP）：由前端按当前缩放上报，原生拖动带跟着走
    private double _titleBarHeightDips = 52;

    private AppWindow? _appWindow;
    private InputNonClientPointerSource? _inputNonClientPointerSource;

    // 窗口是否处于激活态（Window.Activated/Deactivated 维护）：与最小化一起决定
    // 成就提示走窗内提示条还是系统通知。
    private bool _isActive;

    // 前端上报的标题栏交互区（DIP，各元素矩形）：精确注册为 Passthrough（输入穿透交给 HTML），
    // Draggable = 整条标题栏带（Passthrough 优先于 drag rects，重叠无冲突，见 UpdateDragRects）
    private readonly List<RectInt32> _interactionRectsDips = new();

    private delegate IntPtr WndProcDelegate(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

    public MainWindow()
    {
        InitializeComponent();
        Title = "MaaRM";

        // 窗口图标（任务栏/Alt-Tab 显示）：AppWindow.SetIcon 只接受 .ico 路径
        // 从 exe 运行目录向上查找仓库根 assets/icon.ico（避免硬编码本机绝对路径）
        var iconPath = ResolveRepoAssetPath("assets", "icon.ico");
        if (iconPath is not null)
            AppWindow.SetIcon(iconPath);

        // 标题栏：保留系统边框（可缩放），去掉系统标题栏与 —□× 按钮，由 HTML 自绘（win-controls）
        if (AppWindow.Presenter is OverlappedPresenter presenter)
            presenter.SetBorderAndTitleBar(true, false);

        _appWindow = AppWindow;
        _appWindow.Changed += AppWindow_Changed;
        _appWindow.Closing += AppWindow_Closing;
        // 激活态：成就解锁的单通道闸门要用（后台/被遮住时改走系统通知）
        Activated += (_, e) => _isActive = e.WindowActivationState != WindowActivationState.Deactivated;

        // 非客户区指针源：Draggable 空白区系统处理拖动/双击最大化，Passthrough 交互区穿透给 HTML
        _inputNonClientPointerSource = InputNonClientPointerSource.GetForWindowId(AppWindow.Id);
        UpdateDragRects();

        // 最小尺寸：subclass 窗口过程拦截 WM_GETMINMAXINFO（系统级，拖拽/Resize 均被钳制）
        var hwnd = WindowNative.GetWindowHandle(this);
        _wndProcHook = WndProc;
        _oldWndProc = SetWindowLongPtr(hwnd, GWLP_WNDPROC, Marshal.GetFunctionPointerForDelegate(_wndProcHook));

        // 任务栏进度（ITaskbarList3）：初始化失败只降级本能力，不影响窗口
        _taskbar = new TaskbarProgress(hwnd);

        // 启动尺寸：按当前显示器工作区自适应（大屏仍是 1000×700 DIP，小屏夹进工作区），
        // 与 WndProc 的最小尺寸共用 WindowLayout 一套算式；被夹小时在工作区内居中，
        // 大屏保持系统给的落点（与改动前一致）。
        ApplyStartupSizing(hwnd, recenter: false);

        // 宿主更新协调器：与后端生命周期解耦（后端不可用不影响更新状态查询）。
        // 来源固定 = 安装树内随包配置（发行时写入，用户不可改、前端不可传；缺失 = 未配置，
        // 检查诚实返回不可用）；提交闸门 = 后端原子冻结 → 有界退出确认，任一步失败解冻并
        // 放弃提交（见 PrepareForUpdateAsync）；交接失败由壳重启后端（闸门通过 = 后端已
        // 确认退出，见 RestartSidecarAfterHandoffFailureAsync）；提交进入替换相位后由壳做计划内关窗。
        var (prefChannel, prefSource, prefFromPreview) = UpdatePreferences.Load();
        var prefDismissed = UpdatePreferences.LoadDismissedVersion();
        var prefAutoCheck = UpdatePreferences.LoadAutoCheck();
        var coordinator = new UpdateCoordinator(
            feedSource: ReadUpdateSourceFile(),
            installRoot: UpdateLauncher.InstallRoot,
            currentVersion: ShellVersionStamp().Split('+')[0],
            prepareGate: PrepareForUpdateAsync,
            handoffRecovery: RestartSidecarAfterHandoffFailureAsync,
            initialChannel: prefChannel,
            initialSource: prefSource,
            initialAwaitingStable: prefFromPreview,
            initialDismissedVersion: prefDismissed,
            savePreferences: UpdatePreferences.Save,
            saveDismissedVersion: UpdatePreferences.SaveDismissedVersion,
            initialAutoCheck: prefAutoCheck,
            saveAutoCheck: UpdatePreferences.SaveAutoCheck);
        coordinator.ApplyingStarted += ScheduleApplyShutdown;
        // 后台检查提交成功结果 → 页面（提醒点与版本卡自行出现，不要求用户先停在关于页）
        coordinator.AutoCheckCommitted += PostUpdateSnapshot;
        AppRestarter.Scheduled += ScheduleRestartShutdown;
        RpcBridge.AttachCoordinator(coordinator);
        RpcBridge.AttachAppRoot(ResolveRepoRoot()); // 随包文件读取（关于页「开源许可」）

        // 进程内自动检查：首次立即、之后按间隔（锚点是最近一次检查收尾）。
        // 关窗时 Stop 取消等待与在途索引，UI 收尾不同步等 I/O。
        _autoCheck = new UpdateAutoCheck(coordinator);
        _autoCheck.Start();

        // 仓库根（含 pyproject.toml 的目录）作为所有相对路径的锚：venv、前端 HTML 一律以其为基准。
        // 从 exe 基目录向上推导，彻底摆脱硬编码的本机绝对路径，仓库可 clone 到任意位置运行。
        var projectRoot = ResolveRepoRoot();
        if (projectRoot is null)
        {
            Console.Error.WriteLine("[shell] 未找到仓库根（pyproject.toml 向上搜索失败），后端与页面不可用");
        }

        // 1. 启动 Python sidecar（唯一业务后端；失败不阻塞窗口，前端显示 backend unavailable）
        if (projectRoot is not null)
        {
            _sidecar = CreateSidecar(projectRoot);
            _ = ProbeBackendReadyAsync();
        }

        web.WebMessageReceived += OnWebMessageReceived;

        Closed += OnClosed;
        // 自定义 GUI：禁用右键默认上下文菜单（放大预览 / 任意区域右键都不再弹菜单）
        web.CoreWebView2Initialized += (_, _) =>
        {
            if (web.CoreWebView2 is not null)
                web.CoreWebView2.Settings.AreDefaultContextMenusEnabled = false;
        };
        // 滚轮修复：WM_MOUSEWHEEL 投递给键盘焦点窗口，WebView2 无焦点时收不到滚轮
        // （表现为滚轮滚不动、中键点击后才恢复）。页面加载完成后主动聚焦。
        // 同时主动上报一次初始最大化状态（自绘最大化/还原按钮图标需要对齐）
        web.NavigationCompleted += (_, args) =>
        {
            web.Focus(FocusState.Programmatic);
            SendMaximizedState();
            // 新文档对上一个页面收到的倍率一无所知：先忘掉已发缓存，再强制补推一次，
            // 否则同值判断会把这次补发吞掉（新页面停在默认 1.0）。
            _lastUiScale = -1;
            // 页面就绪后补推缩放系数：构造期 WebView2 还没初始化，推过去会丢，
            // 小屏冷启动就会按 1.0 绘制（窗口只有 70% 大，内容必然溢出）。
            // 强制推一次：同一倍率可能已经推过（这次装载的页面没收到）。
            PostUiScale(WindowNative.GetWindowHandle(this), force: true);
            // 升级后的首次启动：页面导航成功 + 后端可用，才向启动器回执，完成「试启动」确认。
            // 导航失败或后端起不来时不回执，启动器超时后回滚到旧版本。
            if (!args.IsSuccess)
            {
                ShellLog.Append("[update] 主页面导航未成功，不写升级健康回执");
                return;
            }
            _pageReady = true;
            TryAckHealth();
        };
        _ = InitializeWebViewAsync();
    }

    /// <summary>
    /// WebView2 显式环境初始化：用户数据目录指定到用户数据根（升级不触碰前端存储），
    /// 环境就绪后才加载前端页面。自定义环境不可用时回落默认初始化（源码/ZIP 兜底，见 WebView2Runtime）。
    /// 必须先 Ensure 再设 Source：先设 Source 会触发控件用默认环境自动初始化，显式环境就接不上了。
    /// </summary>
    private async Task InitializeWebViewAsync()
    {
        var env = await WebView2Runtime.GetOrCreateAsync();
        // 常规资料分区：InPrivate 分区拿到的是内存版 GPU 缓存，首访编译的着色器程序跨启动
        // 不命中，每次启动都要重付 100–250ms 的冷编译停顿；常规分区下 GrShaderCache /
        // ShaderCache 落盘并在下次启动复用（数据页首访最大帧间隔 ~100ms → 22ms，模块管理
        // 弹窗 244ms → 33ms）。代价是资料分区落盘：目录体积以 WebView2 运行时组件为主
        // （约 60MB，随运行时版本一次性下载），GPU 缓存按类封顶，常态启动只改写 KB 级状态。
        // 机理与数据见 shell README「WebView2 渲染与编译缓存」。
        try
        {
            if (env is null)
                throw new InvalidOperationException("自定义环境不可用");
            var options = env.CreateCoreWebView2ControllerOptions();
            options.IsInPrivateModeEnabled = false;
            await web.EnsureCoreWebView2Async(env, options);
        }
        catch (Exception ex)
        {
            ShellLog.Append($"[webview2] 控制选项初始化失败，回落共享环境: {ex.Message}");
            try
            {
                await web.EnsureCoreWebView2Async(env);
            }
            catch (Exception ex2)
            {
                ShellLog.Append($"[webview2] 显式环境初始化失败，回落默认: {ex2.Message}");
                try
                {
                    await web.EnsureCoreWebView2Async(null);
                }
                catch (Exception ex3)
                {
                    ShellLog.Append($"[webview2] 默认初始化也失败，页面不可用: {ex3.Message}");
                    return;
                }
            }
        }
        var indexPath = ResolveRepoAssetPath("apps", "MaaRacingMaster.Shell", "frontend", "index.html");
        if (indexPath is not null)
        {
            // 首次启动预热：冷态（换版本 / 换运行时 / 着色器缓存被清）才显示启动遮罩，
            // 由前端在遮罩后把各页面与重弹窗先画一遍，把着色器编译提前吃掉。
            _warmupRuntimeVersion = env?.BrowserVersionString;
            var cold = RenderWarmup.IsCold(WebView2Runtime.UserDataFolder, _warmupRuntimeVersion,
                ShellVersionStamp());
            _warmupUdf = WebView2Runtime.UserDataFolder;
            // 绝对 windows 路径按文件 URI 解析（auto file:/// scheme），WebView 本地加载；
            // 冷启动追加 warmup=1，index.html 头部脚本据此决定是否保留遮罩。
            var pageUri = new Uri(indexPath);
            web.Source = cold ? new Uri(pageUri, "index.html?warmup=1") : pageUri;
        }
    }

    /// <summary>窗口过程钩子：钳制最小尺寸 + 在尺寸策略可能变化时置脏。
    /// MINMAXINFO 单位 = 物理像素，WindowLayout 已按 DPI 换算，此处不再乘缩放。</summary>
    private IntPtr WndProc(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam)
    {
        if (msg == WM_GETMINMAXINFO)
        {
            EnsureSizing(hWnd);
            var mmi = Marshal.PtrToStructure<MINMAXINFO>(lParam);
            mmi.ptMinTrackSize.X = _sizing.MinTrackWidthPx;
            mmi.ptMinTrackSize.Y = _sizing.MinTrackHeightPx;
            Marshal.StructureToPtr(mmi, lParam, false);
            return IntPtr.Zero;
        }
        // 显示设置变化（分辨率 / 任务栏 / 显示器增删）与 DPI 变化都会让工作区变，
        // 但未必伴随窗口位置或 DPI 变化（RDP 改分辨率就是如此），必须单独监听。
        // 变化后按新工作区重算；窗口装不下新目标就收进来并居中。
        // 拖动 / 缩放进行中只记账：跨屏拖动时 WM_DPICHANGED 会在松手前到达，
        // 此刻改尺寸会把窗口从鼠标底下挪走，统一等 WM_EXITSIZEMOVE。
        if (msg == WM_DPICHANGED || msg == WM_DISPLAYCHANGE
            || (msg == WM_SETTINGCHANGE && wParam.ToInt64() == SPI_SETWORKAREA))
        {
            _sizingDirty = true;
            if (!_inSizeMove) DispatcherQueue.TryEnqueue(() => ReconcileSizing(hWnd));
        }
        else if (msg == WM_ENTERSIZEMOVE)
        {
            _inSizeMove = true;
        }
        // 拖动结束再判断该用哪个尺寸（拖动中不跳），与「松开时判断」的口径一致。
        // 页面还没拿到倍率时（装载时窗口最小化 / 未就绪）这里也要补推，否则会一直按 1.0 绘制
        else if (msg == WM_EXITSIZEMOVE)
        {
            _inSizeMove = false;
            _sizingDirty = true;
            ReconcileSizing(hWnd, WindowLayout.ScaleNeedsResync(_pageScalePending, _scaleForNormalWindow));
        }
        // 窗口状态回到普通形态（从最大化/最小化还原）：期间跳过的显示变化在这里补一次，
        // 并按还原后的客户区重推倍率——最大化期间算出的系数不能留到普通小窗上。
        // 最大化本身不改倍率（只是多显示内容），最小化测不出客户区，两者都不主动推。
        else if (msg == WM_SIZE)
        {
            var kind = wParam.ToInt64();
            if (kind == SIZE_MINIMIZED)
            {
                _wasMinimized = true;
                _awayFromNormal = true;
            }
            else if (kind == SIZE_MAXIMIZED)
            {
                // 最小化期间可能换过屏：补一次对齐（Decide 只在屏幕真变了时才刷新倍率）
                if (_wasMinimized && !_inSizeMove)
                {
                    _wasMinimized = false;
                    _sizingDirty = true;
                    DispatcherQueue.TryEnqueue(() => ReconcileSizing(hWnd));
                }
                _awayFromNormal = true;
            }
            else if (kind == SIZE_RESTORED)
            {
                var resumed = _wasMinimized || _awayFromNormal;
                _wasMinimized = false;
                _awayFromNormal = false;
                var resume = WindowLayout.OnReturnToNormal(resumed, _pageScalePending, _scaleForNormalWindow);
                if (resume.Reconcile && !_inSizeMove)
                {
                    _sizingDirty = true;
                    DispatcherQueue.TryEnqueue(() => ReconcileSizing(hWnd, resume.ForcePost));
                }
            }
        }
        return CallWindowProc(_oldWndProc, hWnd, msg, wParam, lParam);
    }

    /// <summary>尺寸策略：工作区取不到时回落基线（即改动前的固定 1000×700），
    /// 保证启动可用性优先于尺寸适配。</summary>
    private void EnsureSizing(IntPtr hwnd)
    {
        if (!_sizingDirty) return;
        _sizingDirty = false;
        var scale = GetDpiForWindow(hwnd) / 96.0;
        _hasWorkArea = TryGetWorkArea(hwnd, out _workArea);
        _sizing = _hasWorkArea
            ? WindowLayout.Compute(_workArea.Width, _workArea.Height, scale)
            : WindowLayout.Fallback(scale);
    }

    /// <summary>换屏 / 改分辨率 / 拖动结束 / 还原后的对齐：按 <see cref="WindowLayout.Decide"/>
    /// 的三条分支决定改尺寸、挪位置、刷新倍率。最小化与最大化都不碰尺寸。
    /// <paramref name="forcePost"/>：窗口刚回到普通形态时，即使尺寸达标也要把倍率推一次
    /// （否则最大化期间残留的系数会留在普通窗口上）。</summary>
    private void ReconcileSizing(IntPtr hwnd, bool forcePost = false)
    {
        EnsureSizing(hwnd);
        // 最小化时客户区是 0×0，既量不出倍率也不该在这种状态下改窗口；还原后由 WM_SIZE 补一次
        if (IsIconic(hwnd)) return;
        // 拖动 / 缩放循环中不动手：排进队列的回调可能在松手前才跑到，松手时还会再来一次
        if (_inSizeMove) return;

        var dpi = GetDpiForWindow(hwnd);
        var screenChanged = (_lastDpi != 0 && dpi != _lastDpi) || (_hasWorkArea && _hasLastWorkArea
            && (_workArea.X != _lastWorkArea.X || _workArea.Y != _lastWorkArea.Y
                || _workArea.Width != _lastWorkArea.Width || _workArea.Height != _lastWorkArea.Height));
        RememberScreen(dpi);

        var size = AppWindow.Size;
        var scale = dpi / 96.0;
        var fit = WindowLayout.Decide(
            _sizing, size.Width, size.Height, IsOutsideWorkArea(hwnd),
            IsZoomed(hwnd), screenChanged, _sizing.IsClamped(scale));

        if (!fit.Resize)
        {
            // forcePost 是「还原后补发」：要求窗口真的回到普通形态再发，
            // 否则排队的回调可能读到已经最大化的客户区
            if (fit.PostScale || forcePost) PostUiScale(hwnd, requireNormal: forcePost);
            return;
        }
        ApplyStartupSizing(hwnd, fit.Recenter);
    }

    /// <summary>记下这次对齐用的显示器特征（工作区 + DPI），下次用来判断是否换了屏。</summary>
    private void RememberScreen(uint dpi)
    {
        _lastDpi = dpi;
        if (!_hasWorkArea) return;
        _lastWorkArea = _workArea;
        _hasLastWorkArea = true;
    }

    /// <summary>把目标尺寸落到窗口上：夹取（小屏）或越界时按实际生效尺寸在工作区内居中，
    /// 然后把界面缩放系数推给页面（档位由屏幕决定，拖大窗口不改缩放）。</summary>
    private void ApplyStartupSizing(IntPtr hwnd, bool recenter)
    {
        EnsureSizing(hwnd);
        AppWindow.Resize(new SizeInt32(_sizing.StartupWidthPx, _sizing.StartupHeightPx));
        // 定位按系统实际生效的尺寸算：Resize 的请求值会被 MINMAXINFO 向上钳制，
        // 拿请求值居中会把窗口推出工作区。缩放到目标后仍越界（例如从小屏拖到大屏、
        // 窗口从左上角长大顶出右/下边界）同样要拉回来。
        if (_hasWorkArea && (recenter || _sizing.IsClamped(GetDpiForWindow(hwnd) / 96.0)
            || IsOutsideWorkArea(hwnd)))
        {
            var size = AppWindow.Size;
            AppWindow.Move(new PointInt32(
                _workArea.X + Math.Max(0, (_workArea.Width - size.Width) / 2),
                _workArea.Y + Math.Max(0, (_workArea.Height - size.Height) / 2)));
        }
        RememberScreen(GetDpiForWindow(hwnd));
        PostUiScale(hwnd);
    }

    /// <summary>界面缩放系数 = 客户区 ÷ 设计客户区（986×694），上限 1。
    /// 由壳层算好推给页面：拖大窗口时系数不变，元素不会跟着放大。
    /// 客户区退化（最小化 0×0）、页面还没就绪、或补发时窗口还不普通，都只记待发
    /// （<see cref="_pageScalePending"/>）等条件具备再补；只有真正推成功才更新
    /// <see cref="_lastUiScale"/> 与 <see cref="_scaleForNormalWindow"/>——没送到页面就登记，
    /// 会让后续同值判断把这一份吞掉。</summary>
    private void PostUiScale(IntPtr hwnd, bool force = false, bool requireNormal = false)
    {
        try
        {
            if (!GetClientRect(hwnd, out var client)) return;
            var widthPx = client.Right - client.Left;
            var heightPx = client.Bottom - client.Top;
            var scale = GetDpiForWindow(hwnd) / 96.0;
            var widthDips = widthPx / scale;
            var heightDips = heightPx / scale;
            var zoom = Math.Min(1.0, Math.Min(widthDips / 986.0, heightDips / 694.0));
            // 默认窗口的客户区正好是 986×694，浮点误差不应让它变成 0.999
            var value = zoom >= 0.995 ? 1.0 : Math.Round(zoom, 3);
            var windowNormal = !IsZoomed(hwnd) && !IsIconic(hwnd);

            var send = WindowLayout.DecideUiScaleSend(widthPx, heightPx,
                web.CoreWebView2 is not null, windowNormal, force, requireNormal, value, _lastUiScale);
            if (send.Pending)
            {
                _pageScalePending = true;
                return;
            }
            if (!send.Send) return;

            var json = JsonSerializer.Serialize(new { type = "ui-scale", value });
            web.CoreWebView2!.PostWebMessageAsJson(json);
            _lastUiScale = value;
            _pageScalePending = false;
            _scaleForNormalWindow = windowNormal;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[shell] 推送界面缩放失败: {ex.Message}");
        }
    }

    /// <summary>窗口是否伸出当前工作区。判定用 DWM 的可见边框：<c>GetWindowRect</c> 含一圈
    /// 不可见的缩放边框（最大化窗口与贴边窗口都会「超出」工作区），拿它判越界会误收窗口。</summary>
    private bool IsOutsideWorkArea(IntPtr hwnd)
    {
        if (!_hasWorkArea) return false;
        if (!TryGetVisibleFrame(hwnd, out var rect)) return false;
        return rect.Left < _workArea.X || rect.Top < _workArea.Y
            || rect.Right > _workArea.X + _workArea.Width
            || rect.Bottom > _workArea.Y + _workArea.Height;
    }

    private static bool TryGetVisibleFrame(IntPtr hwnd, out RECT rect)
    {
        const int DWMWA_EXTENDED_FRAME_BOUNDS = 9;
        return DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, out rect, Marshal.SizeOf<RECT>()) == 0
            || GetWindowRect(hwnd, out rect);
    }

    /// <summary>当前窗口所在显示器的工作区（物理像素，含屏幕原点；主屏左侧的副屏为负值）。
    /// 返回的是**桌面坐标**（与 AppWindow.Move 同一套），不是显示器内偏移——
    /// DisplayArea.WorkArea 的 X/Y 是显示器内偏移，直接拿去做定位会把窗口挪到主屏。
    /// 取不到时返回 false。</summary>
    private bool TryGetWorkArea(IntPtr hwnd, out RectInt32 workArea)
    {
        workArea = default;
        var monitor = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        if (monitor == IntPtr.Zero) return false;
        var info = new MONITORINFO { cbSize = Marshal.SizeOf<MONITORINFO>() };
        if (!GetMonitorInfo(monitor, ref info)) return false;
        // rcWork 是左/上/右/下四条边，不是宽高——必须先相减再交给尺寸算式
        var width = info.rcWork.Right - info.rcWork.Left;
        var height = info.rcWork.Bottom - info.rcWork.Top;
        if (width <= 0 || height <= 0) return false;
        workArea = new RectInt32(info.rcWork.Left, info.rcWork.Top, width, height);
        return true;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct POINT
    {
        public int X;
        public int Y;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MINMAXINFO
    {
        public POINT ptReserved;
        public POINT ptMaxSize;
        public POINT ptMaxPosition;
        public POINT ptMinTrackSize;
        public POINT ptMaxTrackSize;
    }

    [DllImport("user32.dll", SetLastError = true)]
    private static extern IntPtr SetWindowLongPtr(IntPtr hWnd, int nIndex, IntPtr dwNewLong);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern IntPtr CallWindowProc(IntPtr lpPrevWndFunc, IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

    [DllImport("user32.dll")]
    private static extern uint GetDpiForWindow(IntPtr hwnd);

    private const uint MONITOR_DEFAULTTONEAREST = 2;

    [StructLayout(LayoutKind.Sequential)]
    private struct RECT
    {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MONITORINFO
    {
        public int cbSize;
        public RECT rcMonitor;
        public RECT rcWork;
        public uint dwFlags;
    }

    [DllImport("user32.dll")]
    private static extern IntPtr MonitorFromWindow(IntPtr hwnd, uint flags);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern bool GetMonitorInfo(IntPtr monitor, ref MONITORINFO info);

    [DllImport("user32.dll")]
    private static extern bool GetClientRect(IntPtr hwnd, out RECT rect);

    [DllImport("user32.dll")]
    private static extern bool GetWindowRect(IntPtr hwnd, out RECT rect);

    [DllImport("user32.dll")]
    private static extern bool IsZoomed(IntPtr hwnd);

    [DllImport("user32.dll")]
    private static extern bool IsIconic(IntPtr hwnd);

    [DllImport("dwmapi.dll")]
    private static extern int DwmGetWindowAttribute(IntPtr hwnd, int attr, out RECT value, int size);

    /// <summary>HTML 标题栏双区域注册：Draggable = 整条标题栏带（系统处理拖动 +
    /// 双击最大化）；Passthrough = 各交互区精确矩形（brand/tabs/win-controls，输入穿透交给 HTML）。
    /// Passthrough 优先于 drag rects，故交互区之间的空白（如 tabs 右侧）保持可拖拽。
    /// 标题栏高度由前端按当前缩放后实际上报（整体缩放后不再是固定 52 DIP）。
    /// 坐标单位物理像素（系统级 hit-test），与 WndProc 的 DPI 换算一致。</summary>
    private void UpdateDragRects()
    {
        var scale = GetDpiForWindow(WindowNative.GetWindowHandle(this)) / 96.0;
        int width = AppWindow.Size.Width;
        int top = (int)(_titleBarHeightDips * scale);
        AppWindow.TitleBar.SetDragRectangles(new[] { new RectInt32(0, 0, width, top) });
        var passthrough = _interactionRectsDips
            .Select(d => new RectInt32(
                (int)(d.X * scale),
                (int)(d.Y * scale),
                (int)(d.Width * scale),
                (int)(d.Height * scale)))
            .ToArray();
        _inputNonClientPointerSource?.SetRegionRects(NonClientRegionKind.Passthrough, passthrough);
    }

    // ---------- HTML → C# → Python 转发 ----------

    private void OnWebMessageReceived(WebView2 sender, CoreWebView2WebMessageReceivedEventArgs args)
    {
        try
        {
            using var doc = JsonDocument.Parse(args.WebMessageAsJson);
            var root = doc.RootElement;
            var msgType = root.TryGetProperty("type", out var t) ? t.GetString() : "";
            if (msgType == "drag-exclude")
            {
                // 前端上报标题栏交互区（DIP，各元素矩形）+ 缩放后的标题栏高度
                // → 重算非客户区双区域（不回复）
                _interactionRectsDips.Clear();
                if (root.TryGetProperty("titleBarHeight", out var h) && h.ValueKind == JsonValueKind.Number)
                    _titleBarHeightDips = h.GetDouble();
                if (root.TryGetProperty("rects", out var arr) && arr.ValueKind == JsonValueKind.Array)
                {
                    foreach (var r in arr.EnumerateArray())
                    {
                        if (r.ValueKind != JsonValueKind.Object) continue;
                        _interactionRectsDips.Add(new RectInt32(
                            (int)r.GetProperty("x").GetDouble(),
                            (int)r.GetProperty("y").GetDouble(),
                            (int)r.GetProperty("w").GetDouble(),
                            (int)r.GetProperty("h").GetDouble()));
                    }
                }
                UpdateDragRects();
            }
            else if (msgType == "win-action")
            {
                // 自绘标题栏按钮 → 窗口控制
                var action = root.GetProperty("action").GetString();
                switch (action)
                {
                    case "minimize": MinimizeWindow(); break;
                    case "maximize": ToggleMaximizeWindow(); break;
                    case "close": CloseWindow(); break;
                    case "peep-float": TogglePeepWindow(); break; // 预览「悬浮窗」按钮
                }
            }
            else if (msgType == "call")
            {
                // RPC 转发已抽到 RpcBridge（与 PEEP 悬浮窗共用同一实现，回发按 sender 定位）
                RpcBridge.TryHandleCall(sender, root);
            }
            else if (msgType == "warmup-done")
            {
                // 前端预热完成后落标记：同版本下次启动不再显示遮罩
                RenderWarmup.MarkDone(_warmupUdf, _warmupRuntimeVersion, ShellVersionStamp());
                ShellLog.Append("[warmup] 界面首次预热完成，已记录标记");
            }
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[shell] webmessage 解析失败: {ex.Message}");
        }
    }

    // ---------- 自绘标题栏：窗口控制 + 最大化状态上报 ----------

    private void MinimizeWindow()
    {
        if (AppWindow.Presenter is OverlappedPresenter p) p.Minimize();
    }

    private void ToggleMaximizeWindow()
    {
        if (AppWindow.Presenter is not OverlappedPresenter p) return;
        if (p.State == OverlappedPresenterState.Maximized) p.Restore();
        else p.Maximize();
    }

    private void CloseWindow()
    {
        EnterClosing(); // 先进入关窗态，再关：迟到的轮次事件不会再弹通知
        Close();
    }

    // ---------- sidecar 事件 → 壳侧轮次状态机 ----------

    // 事件来自读流线程：一律封回 UI 线程再动任务栏/通知/窗口
    private void OnSidecarEvent(string evt, JsonElement data)
    {
        DispatcherQueue.TryEnqueue(() => HandleSidecarEvent(evt, data));
    }

    private void OnBackendExited(int? exitCode)
    {
        DispatcherQueue.TryEnqueue(() => HandleBackendExited(exitCode));
    }

    private void HandleSidecarEvent(string evt, JsonElement data)
    {
        switch (evt)
        {
            case "round_started":
                HandleRoundStarted();
                break;
            case "round_ended":
                HandleRoundEnded(data);
                break;
            case "auto_exit":
                HandleAutoExit();
                break;
            case "achievement_unlocked":
                HandleAchievementUnlocked(data);
                break;
        }
    }

    private void HandleRoundStarted()
    {
        if (_roundState == RoundState.Closing) return; // 关窗后迟到的开始事件不重新点亮
        _roundState = RoundState.Running;
        _taskbar?.SetRunning();
    }

    private void HandleRoundEnded(JsonElement data)
    {
        if (_roundState == RoundState.Closing) return; // 用户主动关窗/关停：一律不提示
        _roundState = RoundState.Settled;
        _taskbar?.Clear();

        var outcome = TryGetString(data, "outcome");
        // 只有用户本轮主动按停止不弹通知；需要更新这类非点击收停仍要提示
        if (outcome is not ("completed" or "failed" or "needs_action")) return;
        var title = TryGetString(data, "title");
        if (string.IsNullOrEmpty(title)) return;
        App.Notifications?.Show(title!, TryGetString(data, "body") ?? string.Empty);
    }

    private void HandleAchievementUnlocked(JsonElement data)
    {
        // 关窗过程不发迟到通知（与轮次通知同闸门）。
        if (_roundState == RoundState.Closing) return;
        // 单通道显示：窗口在前台且未最小化 → 窗内提示条；否则走系统通知。
        // 只看最小化不够——窗口在后台被其他窗口遮住时，提示条会推到看不见的地方。
        if (IsWindowForeground())
        {
            PostAchievement(data);
            return;
        }
        var title = TryGetString(data, "title");
        if (string.IsNullOrEmpty(title)) return;
        App.Notifications?.Show(title!, TryGetString(data, "description") ?? string.Empty);
    }

    /// <summary>窗口可见并可被用户看到：已激活且未最小化。</summary>
    private bool IsWindowForeground()
        => _isActive &&
           !(AppWindow.Presenter is OverlappedPresenter { State: OverlappedPresenterState.Minimized });

    private void PostAchievement(JsonElement data)
    {
        try
        {
            var json = JsonSerializer.Serialize(new { type = "achievement", data });
            web.CoreWebView2?.PostWebMessageAsJson(json);
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[shell] 推送成就解锁事件失败: {ex.Message}");
        }
    }

    private void HandleBackendExited(int? exitCode)
    {
        if (_roundState == RoundState.Closing) return; // 我们自己关的
        // 同一进程世代只发一次死亡事件，闸门在传输层实例上（PythonSidecar._exitReported）
        _taskbar?.Clear();

        string title;
        string body;
        if (_roundState == RoundState.Running)
        {
            // 轮次被截断，且不会再有轮次结束通知来补位
            title = "运行中断";
            body = exitCode == 0 ? "后端进程已退出（退出码 0）" : "后端异常退出" + FormatExitCode(exitCode);
        }
        else
        {
            // Settled / NoRound：本轮结局（若有）已单独报过，这里只报进程死亡这一件新事
            title = exitCode == 0 ? "后端进程已退出" : "后端进程异常退出";
            body = exitCode.HasValue ? $"退出码 {exitCode.Value}" : "与界面的连接已断开";
        }
        App.Notifications?.Show(title, body);
    }

    private static string FormatExitCode(int? exitCode)
        => exitCode.HasValue ? $"（退出码 {exitCode.Value}）" : string.Empty;

    private static string? TryGetString(JsonElement data, string name)
        => data.ValueKind == JsonValueKind.Object &&
           data.TryGetProperty(name, out var p) &&
           p.ValueKind == JsonValueKind.String
            ? p.GetString()
            : null;

    // 自动退出属于主动关停：延迟只为把刚发出的通知交给系统，之后不再有通知
    private void HandleAutoExit()
    {
        if (_roundState == RoundState.Closing) return;
        EnterClosing();
        if (_closeScheduled) return;
        _closeScheduled = true;
        var dispatcher = DispatcherQueue; // 先取：延迟期间窗口可能已关，避免在线程池访问已销毁窗口属性
        _ = Task.Run(async () =>
        {
            await Task.Delay(TimeSpan.FromSeconds(1.8));
            dispatcher.TryEnqueue(() =>
            {
                try
                {
                    if (!_windowClosed) Close();
                }
                catch (Exception ex)
                {
                    // 关窗竞态（用户已手动关闭）：不再重复关
                    Console.Error.WriteLine($"[shell] 自动退出关窗失败: {ex.Message}");
                }
            });
        });
    }

    private void EnterClosing()
    {
        _roundState = RoundState.Closing;
        _taskbar?.Clear();
    }

    // 系统关闭（Alt+F4 等）先于 Closed 触发：进入关窗态，压制迟到的轮次/死亡通知
    private void AppWindow_Closing(AppWindow sender, AppWindowClosingEventArgs args) => EnterClosing();

    // Presenter 变化（最大化/还原）→ 通知前端切换最大化/还原图标；
    // 尺寸变化（拖拽缩放）→ 重算非客户区 Draggable/Passthrough 区域。
    // 坑：Restore 后常只触发 DidSizeChange 而不触发 DidPresenterChange，
    // 故两者任一变化都检查并上报最大化状态（前端按值幂等设置，重复消息无副作用）
    private void AppWindow_Changed(AppWindow sender, AppWindowChangedEventArgs args)
    {
        if (args.DidSizeChange)
            UpdateDragRects();
        // 换显示器 / 移出工作区：下限要按新屏幕重算（只重算，不改窗口尺寸与位置）
        if (args.DidPositionChange)
            _sizingDirty = true;
        if (!args.DidSizeChange && !args.DidPresenterChange) return;
        if (sender.Presenter is not OverlappedPresenter presenter) return;
        PostMaximizedState(presenter.State == OverlappedPresenterState.Maximized);
    }

    private void SendMaximizedState()
    {
        if (AppWindow.Presenter is not OverlappedPresenter presenter) return;
        PostMaximizedState(presenter.State == OverlappedPresenterState.Maximized);
    }

    private void PostMaximizedState(bool value)
    {
        try
        {
            var json = JsonSerializer.Serialize(new { type = "maximized", value });
            web.CoreWebView2?.PostWebMessageAsJson(json);
        }
        catch (Exception ex)
        {
            // 窗口关闭边缘 Presenter 变化时 WebView 可能已释放，忽略即可
            Console.Error.WriteLine($"[shell] 上报最大化状态失败: {ex.Message}");
        }
    }

    /// <summary>后台检查提交成功结果 → 页面。回调可能来自检查任务的线程：
    /// 封回 UI 线程后核对窗口生命周期与 WebView2 可用性，关窗边缘的迟到推送直接丢弃。
    /// 页面初始化时的 update_status 查询可补回导航间错过的推送。</summary>
    private void PostUpdateSnapshot(UpdateSnapshot snapshot)
    {
        var dispatcher = DispatcherQueue;
        _ = Task.Run(() =>
        {
            dispatcher.TryEnqueue(() =>
            {
                if (_windowClosed) return;
                try
                {
                    var json = JsonSerializer.Serialize(new { type = "update-status", data = snapshot });
                    web.CoreWebView2?.PostWebMessageAsJson(json);
                }
                catch (Exception ex)
                {
                    Console.Error.WriteLine($"[shell] 推送更新快照失败: {ex.Message}");
                }
            });
        });
    }

    // ---------- PEEP 悬浮窗（脱离 GUI 的置顶播放器窗） ----------

    private PeepWindow? _peepWindow;

    /// <summary>
    /// 打开/激活 PEEP 悬浮窗（单例：已开则只激活，不重复创建）。
    /// 打开期间向主界面广播 peep-floating=true，主界面预览卡退化为占位符并停止拉帧
    /// —— 消费者互斥：同一时刻只有一个帧消费者。
    /// </summary>
    private void TogglePeepWindow()
    {
        if (_peepWindow is not null)
        {
            _peepWindow.Activate();
            return;
        }

        var peepHtml = ResolveRepoAssetPath("apps", "MaaRacingMaster.Shell", "frontend", "peep.html");
        if (peepHtml is null)
        {
            Console.Error.WriteLine("[shell] 未找到 frontend/peep.html，悬浮窗无法打开");
            return;
        }

        try
        {
            var win = new PeepWindow(peepHtml, AppWindow);
            win.Closed += (_, _) =>
            {
                _peepWindow = null;
                PostPeepFloating(false); // 关窗即还原：主界面卡片恢复并接管拉帧
            };
            _peepWindow = win;
            win.Activate();
            PostPeepFloating(true);
        }
        catch (Exception ex)
        {
            _peepWindow = null;
            Console.Error.WriteLine($"[shell] 悬浮窗创建失败: {ex.Message}");
        }
    }

    /// <summary>向主界面广播悬浮态（前端据此切换预览卡/占位符并交接帧消费者）。</summary>
    private void PostPeepFloating(bool value)
    {
        try
        {
            var json = JsonSerializer.Serialize(new { type = "peep-floating", value });
            web.CoreWebView2?.PostWebMessageAsJson(json);
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[shell] 广播悬浮态失败: {ex.Message}");
        }
    }

    // ---------- 关闭钩子：grace period shutdown ----------

    private void OnClosed(object sender, WindowEventArgs args)
    {
        _windowClosed = true;
        EnterClosing();

        // 0. 自动检查调度停止：取消等待与在途索引，不把网络 I/O 带进关窗收尾
        try
        {
            _autoCheck?.Dispose();
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[shell] 自动检查调度停止异常: {ex.Message}");
        }
        _autoCheck = null;

        // 0. 悬浮窗连带销毁：主窗口退出后它不再有可依附的后端，留下来只会是黑窗
        try
        {
            _peepWindow?.Close();
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[shell] 悬浮窗关闭异常: {ex.Message}");
        }
        _peepWindow = null;

        if (_sidecar is not null)
        {
            try
            {
                // UI 线程同步 await 带 UI SynchronizationContext 的 async 会死锁
                // （OnClosed 在 UI 线程，ShutdownAsync 内部 await 需要回 UI 上下文续体）。
                // Task.Run 把整个调用挪到线程池（无 SynchronizationContext），
                // 同步等待只阻塞本线程，不会死锁；最坏等待 grace 3s + 强杀确认 5s。
                var shutdown = Task.Run(() => _sidecar.ShutdownAsync(TimeSpan.FromSeconds(3)))
                    .GetAwaiter().GetResult();
                if (!shutdown.ConfirmedExit)
                {
                    // 未确认退出的事实不吞掉：日志留痕（升级前由更新协调以此判断能否提交）
                    ShellLog.Append("[sidecar] 关窗关停未确认退出（grace 3s + 强杀确认 5s 内仍未退出）");
                }
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"[shell] sidecar 关闭异常: {ex.Message}");
            }
            _sidecar.Dispose();
            RpcBridge.Attach(null); // 解绑后端：此后任何窗口的 RPC 一律回 backend unavailable
        }

        _taskbar?.Dispose();
        _taskbar = null;
    }
}
