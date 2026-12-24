# MaaRacingMaster.Shell — GUI 壳工程（WinUI 3 + WebView2）

> **本文件是什么**：壳工程与 sidecar transport 的**施工事实**——锁定版本、宿主选型与窗口形态取舍、WinUI 3 API 细节、构建坑、IPC 契约。
> **本文件不是什么**：不是 Python 业务后端实现（见 [`maaracing_master/core/sidecar.py`](../../maaracing_master/core/sidecar.py) 与各模块源码）、不是前端与图标规范（见 [frontend/README.md](./frontend/README.md)）。
> **继承**：通用协作规则见 [`AGENTS.md`](../../AGENTS.md)。

## 职责边界

`MaaRacingMaster.Shell.exe` 只做三件事：**窗口、启停 Python sidecar、转发消息**。**C# 壳绝不进业务逻辑**——Controller 与步骤业务一律留在 Python 侧（`core/sidecar.py` 是唯一业务后端）。

- **内置步骤配置面准入规则**：内置步骤（启动 / 关闭游戏，`frontend/js/run.js` 的 `BUILTIN_FIELDS`）的配置面**只放用户可决项**（程序路径、启动参数、两个时限）。进程如何拉起、失败如何回退、窗口如何定位等实现策略由步骤自身承担，不进配置面板、不留隐藏开关；新增配置项前须先满足「这是用户能决定的事吗」。游戏窗口定位由控制器唯一入口按「已接管且有效句柄 → 按进程名 → 按窗口标题关键词」单一顺序执行（标题仅作末级回退，不可调换）；界面改版导致启动链过不去时，应急做法是将「启动游戏」移出任务列表、手动进大厅后再跑后续模块（实现与回归锁见 [`core/controller.py`](../../maaracing_master/core/controller.py)、[`core/builtin_steps.py`](../../maaracing_master/core/builtin_steps.py)、[`tests/test_controller_step_link.py`](../../tests/test_controller_step_link.py)、[`tests/test_builtin_launch_hall.py`](../../tests/test_builtin_launch_hall.py)）。

| 文件 | 职责 |
|---|---|
| `Program.cs` | 入口（`DISABLE_XAML_GENERATED_MAIN`）+ 单实例互斥 |
| `App.xaml(.cs)` | 应用生命周期、UAC 提权环境变量注入 |
| `MainWindow.xaml(.cs)` | 主窗口、WebView2 加载、非客户区双区域（`InputNonClientPointerSource`）与 HTML 自绘窗口按钮的消息处理 |
| `PeepWindow.xaml(.cs)` | PEEP 悬浮窗（工具窗 + 置顶 + 无系统边框，标题栏 HTML 自绘） |
| `RpcBridge.cs` | HTML ↔ C# ↔ sidecar 的 RPC 转发（主窗口与 PEEP 窗**共用**：回发按 `sender.CoreWebView2` 定位，不依赖窗口实例字段，故各窗互不串台） |
| `PythonSidecar.cs` | JSONL transport（见下） |
| `WebView2RuntimeUpdater.cs` | 运行时版本查询与按需更新：固定微软官方跳转、验签后静默安装；装完重启本程序才换用新版本 |
| `UpdateCoordinator.cs` | 应用级更新的唯一宿主：检查（含镜像回退与短预算索引）、下载、提交的状态机；渠道/来源/目标只由它决定 |
| `UpdateAutoCheck.cs` | 进程内后台自动检查调度：启动即查、按固定间隔重复，等待走 `TimeProvider` + 令牌，关窗可立即打断 |
| `UpdatePreferences.cs` | 用户级更新偏好（渠道 / 下载源 / 自动检查开关 / 「本次更新不再提示」），读改写串行化且各保存路径互不覆盖字段 |
| `AppRestarter.cs` | 计划内重启：拉起等待进程，等本进程退出后按同一路径拉起新实例（源码/打包共用） |
| `TaskbarProgress.cs` | 任务栏进度（`ITaskbarList3`）：运行期不确定进度，结束/关窗熄灭；失败只降级本能力 |
| `AppNotifications.cs` | 系统通知：Windows 老版 Toast 通道，只显示、不注册点击激活 |
| `app.manifest` | UAC 提权声明（一次提权，child 继承） |
| `NuGet.Config` | 项目级包源（见「NuGet 网络坑」） |

PEEP 帧消费有两个展示位：数据页预览卡与独立悬浮窗，共用 `frontend/peep-consumer.js`。互斥由「数据页是否可见 + 悬浮窗是否打开」决定，同一时刻只有一处真正拉帧；悬浮窗存在期间主界面卡片退化为占位符。悬浮窗不记忆位置/尺寸，随主窗口退出连带销毁。

更新走便携 ZIP 自更新——`UpdateProtocol`（清单与兼容闸门）、`UpdateSourceClient`（来源配置与版本标记）、`UpdateTransport`（HTTP / 本地目录取包）、`UpdateTree`（树摘要）、`UpdateStager`（整包按清单裁剪、增量按旧树应用）、`UpdateLauncher`（事务、交接汇报、健康回执）在壳内完成准备，换目录、回执超时回滚与崩溃残留恢复由原生薄启动器 [`apps/MaaRacingMaster.Launcher`](../MaaRacingMaster.Launcher/launcher.c) 执行。

## 锁定版本与依赖

| 项 | 取值 | 说明 |
|---|---|---|
| 目标框架 | `net8.0-windows10.0.19041.0` | .NET SDK 8.0.x（验证用 8.0.123；CI 同为 8.0.x） |
| Windows App SDK | **1.8.260710003** | NuGet meta 包，依赖拆成 9 个子包，restore 自动拉 |
| WebView2 | 随 WindowsAppSDK 提供 | WinUI 3 用 `Microsoft.UI.Xaml.Controls.WebView2`，无需单独引 WebView2 SDK |
| 部署形态 | `WindowsPackageType=None` + `WindowsAppSDKSelfContained=true` | 未打包应用，免装 Windows App Runtime |

## NuGet 网络坑

| 坑点 | 说明 | 解法 |
|---|---|---|
| nuget.org 可能被网络阻断 | dotnet 报 SSL EOF，而 curl 能 302 到 CDN | 换 **Azure CN 镜像** `https://nuget.azure.cn/v3/index.json`（restore 可用） |
| `dotnet restore --source <源名>` 被当路径 | 源名被解析为相对目录 | 用**项目级** `NuGet.Config`（`<clear/>` + 指定源），restore 不带 `--source` |
| 需要本地包源 | — | `dotnet nuget add source <dir>`（或手动下 nupkg 到目录） |

## 窗口形态与标题栏（决策与施工）

> **本节是宿主选型、窗口形态与取舍理由的唯一住户**。

**宿主定案**：正式 GUI 采用 **WinUI 3 壳（`AppWindowTitleBar` / 非客户区系统级处理）+ WebView2 HTML 前端 + Python sidecar**。WebView2 是独立 HWND 且铺满客户区，同时满足「离线 HTML 前端 + 原生窗口行为（DWM 动画 / Snap）+ 可用窗口拖动区」且不得回退到被否方案：

- **Tauri v2（被否）**：Windows 无 Overlay 实现。
- **WPF `WindowChrome`（被否）**：WebView2 airspace 遮挡客户区并吞掉鼠标输入。
- **`FormBorderStyle.None` 类方案（被否）**：无 `WS_CAPTION`，拿不到 DWM 动画。

**标题栏决策**：**保留系统边框（可缩放），移除系统标题栏与 —□× 按钮，窗口控制由 HTML 自绘。**

四条形态：

1. **非客户区**：`OverlappedPresenter.SetBorderAndTitleBar(true, false)`——保留边框与缩放语义，去掉系统标题栏与按钮。
2. **自绘按钮**：WebView2 内 HTML `win-controls`（SVG 图标）经 `win-action` 消息驱动 C# 执行最小化 / 最大化 / 关闭；`AppWindow.Changed` 上报最大化状态，切换还原 / 最大化图标。
3. **非客户区双区域**：`InputNonClientPointerSource` 注册两类——`Draggable` = 整条标题栏带（`SetDragRectangles`，空白处由系统处理拖动与双击最大化）、`Passthrough` = `.brand` / `.tabs` / `.win-controls` 的精确矩形（输入穿透交给 HTML）。**Passthrough 优先于 drag rects**，故交互区之间的空白仍可拖拽。
4. **置灰联动整体删除**：自绘按钮是 HTML 元素，模态遮罩天然覆盖，不需要任何按钮状态同步。

**为什么（取舍理由）**：定案 WinUI 3 宿主时，标题栏原取「HTML 自绘视觉 + **native caption buttons overlay**」形态（Electron `titleBarOverlay` 类）。该形态的运行成本是**系统按钮不认识 HTML 模态层**：系统 caption buttons 画在非客户区，模态遮罩覆盖不到它们，必须由应用自己置灰——为此维护了一整套状态同步（C# `SetCaptionButtonsDimmed` 与 `CaptionBg*` / `DimBg*` 常量、JS `notifyModalState` / `modalOpenCount`、HTML `header-spacer` 占位），且每新增一个弹窗都要接入这套联动。改自绘后模态与按钮的一致性由 DOM 层叠天然保证。

**代价与约束**：

- **窗口控制按钮、标题栏高度与交互区只能经 `InputNonClientPointerSource` + HTML 维护**，不得改回「系统绘制按钮 + 应用补置灰逻辑」的形态；
- 前端 `.brand` / `.tabs` / `.win-controls` 的矩形必须**逐元素上报**（`app.js`），否则交互区会被 draggable 带吃掉（表现为双击触发最大化）；
- 尺寸变化须重算两类区域（`AppWindow.Changed` → `UpdateDragRects`）。

**被否方案**：

- **native caption buttons overlay**——系统按钮与 HTML 模态层无法自动协同，需常驻一套置灰状态同步（已随本决策删除）；
- **客户区内自绘并自管拖动**（更早的 frameless + JS `begin_window_drag` 路线）——失去系统拖动 / 双击最大化 / Snap 与 DWM 动画；现行形态的拖动仍由系统在 `Draggable` 区处理。

### API 细节与坑

| API | 用途 | 注意 |
|---|---|---|
| `OverlappedPresenter.SetBorderAndTitleBar(true, false)` | 保留系统边框（可缩放），移除系统标题栏与 —□× 按钮 | 窗口控制改由 HTML `win-controls` 自绘（形态与理由见本节上文） |
| `InputNonClientPointerSource.GetForWindowId(...).SetRegionRects(...)` | 非客户区双区域注册 | `Draggable` = 整条标题栏带（系统处理拖动 / 双击最大化）；`Passthrough` = `.brand` / `.tabs` / `.win-controls` 精确矩形（输入穿透交给 HTML）。**Passthrough 优先于 drag rects** |
| `AppWindow.TitleBar.SetDragRectangles(RectInt32[])` | Draggable 区 | **物理像素**；窗口尺寸变化（`AppWindow.Changed` + `args.DidSizeChange`）需重设 |
| `Window.AppWindow` / `AppWindow.Changed` | 获取 AppWindow / 状态回传 | 最大化状态回传前端以切换还原 / 最大化图标；Windows App SDK 1.4+ |

- **标题栏交互区必须逐元素上报**：顶部整条设为 draggable 时，双击 tab / 品牌 / 窗口按钮区会被「标题栏」行为吃掉（触发最大化）。方案：前端测量 `.brand` / `.tabs` / `.win-controls` 各元素矩形 → 上报 C# → 按 DPI 换算注册为 `Passthrough`，交互区之间的空白保持可拖拽。坐标基准 = 窗口左上角（HTML 延伸进标题栏后 DOM (0,0) 即窗口左上角）。
- **窗口按钮是 HTML 元素**：最小化 / 最大化 / 关闭经消息驱动 C#；模态遮罩天然覆盖按钮，**不需要**任何系统按钮置灰联动（旧形态的 `SetCaptionButtonsDimmed` / `modalOpenCount` 已随本决策删除）。
- **PEEP 悬浮窗同类形态**：工具窗 + 置顶 + 无系统边框、标题栏 HTML 自绘（见「职责边界」的 `PeepWindow.xaml(.cs)`）。
- **单实例互斥**：`AcquireSingleInstance()` 用命名 Mutex（`Global\MaaRM_SingleInstance`，权限异常降级会话级）检测已有实例 → `MessageBoxW` 询问「启动新进程（`taskkill /T` 连 sidecar 杀旧进程）或取消保留旧进程」；旧进程被强杀后接管 Mutex 需捕获 `AbandonedMutexException`。
- Snap Layout hover 不出现（按钮由 HTML 承担，系统不在其上弹 SnapAssist，未深究）。

### 窗口尺寸与界面缩放

**目标**：默认窗口只占工作区的 70%，界面再等比缩放到窗口里——小屏也不能把屏幕占满。允许手动拖大与最大化（缩放系数不变），那是用户主动要更多内容。

| 项 | 口径 |
|---|---|
| 目标尺寸 | `min(1000×700 DIP 基线, 工作区 × 0.7)`，宽高各自算（`WindowLayout.cs`，纯函数、无 WinRT 依赖，探针 `sizing` 模式直接链接它做回归） |
| 大屏 | 工作区 ≥ 基线 ÷ 0.7 时取基线，启动尺寸、位置与改动前完全一致 |
| 最小尺寸 | 等于目标尺寸：拖不窄也拖不矮；可拖大，拖大时缩放系数不变（元素不放大，只多显示内容） |
| 界面缩放 | 壳层算 `客户区 ÷ 986×694`（986×694 是基线窗口的客户区），经 `ui-scale` 消息推给页面；页面不从视口自己推算。每次导航完成先清掉「已发」缓存再强制补推一次——新文档对上一个页面收到过什么一无所知 |
| 换屏 / 改分辨率 | 拖动结束（`WM_EXITSIZEMOVE`）判断档位，显示设置变化（`WM_DISPLAYCHANGE` / `WM_SETTINGCHANGE` + `SPI_SETWORKAREA` / `WM_DPICHANGED`）立即判断；窗口小于新目标或超出新工作区时收回并居中 |
| 越界判定 | 用 DWM 的可见边框（`DWMWA_EXTENDED_FRAME_BOUNDS`），不拿 `GetWindowRect`：后者含一圈隐形缩放边框，最大化窗口与贴边窗口都会「超出」工作区，按它判会把正常窗口误收回来 |
| 最大化 | 尺寸与位置归系统（改分辨率后系统自己按新工作区铺满）；最大化本身不改倍率（只是多显示内容），只有换屏才刷新 |
| 最小化 / 还原 | 最小化时客户区是 0×0：重算与倍率推送都跳过（否则会推出 0 倍率）。还原有两条路径——普通还原发 `SIZE_RESTORED`、最小化前已最大化发 `SIZE_MAXIMIZED`。还原时**默认沿用现有倍率**（同屏手动拉大后字号不变），只有两种情况重推：页面还没拿到过倍率（装载时窗口不可用/退化），或上次推的是最大化/最小化时的几何。补发还要求窗口真的回到普通形态——排进队列的回调可能排在窗口又变最大化之后 |
| 拖动中 | `WM_ENTERSIZEMOVE` 到 `WM_EXITSIZEMOVE` 之间只记账不动手：跨屏拖动时 `WM_DPICHANGED` 会在松手前到达，此刻改尺寸会把窗口从鼠标底下挪走 |
| 换屏后的倍率 | 换屏 / 改分辨率时即使窗口尺寸已达标也要重推倍率（否则小屏的倍率会被带到新屏，文字一直很小）；同屏手动拉大仍不重推，元素不放大。换屏判定同时比工作区矩形与 DPI——改缩放比例时工作区的像素矩形不变 |
| 工作区坐标 | `GetMonitorInfo().rcWork` 给的是左/上/右/下四条边，宽高必须相减；它已经是桌面坐标，可直接配合 `AppWindow.Move` |
| 拖动带高度 | 由前端随 `drag-exclude` 上报缩放后的标题栏高度，壳层不再写死 52 DIP |
| 承诺线 | 720p @125% 及以上。更极端的组合窗口装得下但字号约 7 DIP，不承诺 |

**不变量**：不做宽度断点、不重排布局；横向滚动在任何档位都不允许出现（纵向滚动正常）。缩放态下所有浮层的坐标必须同时换算目标矩形与布局视口（实测 0.5 倍时布局宽是 `innerWidth / 0.5`，只换算矩形会让遮罩盖不全）；样式表里拿 `vh` 当「占可见高度几成」的地方必须除以缩放系数（`100vh` 解析的是缩放前的视口，0.56 倍下只有布局视口的一半）。

**验证入口**：`dotnet run --project tools/ShellContractProbe -c Debug -- sizing`（多组屏幕配置 + 大屏不变 + 小屏留白 + 重算分支），静态锁在 `tests/test_shell_window_layout.py`。

## 运行期反馈（任务栏 / 系统通知）

轮次的亮点与提示由壳侧四态驱动：`NoRound`（本进程还没跑过轮次）/ `Running`（收到开始、未收到结束）/ `Settled`（收到结束）/ `Closing`（已进入关窗或主动关停）。状态只由事件通道迁移，不读前端 250ms 轮询。

| 能力 | 实现 |
|---|---|
| 任务栏进度 | `ITaskbarList3`：轮次开始置不确定进度（`TBPF_INDETERMINATE`），轮次结束/后端退出/进入关窗即熄灭；不设百分比。初始化失败整体降级；运行中单次设置失败只记诊断（写 `logs/shell.log`，GUI 无控制台），不改变轮次状态。验证入口：`dotnet run --project apps/MaaRacingMaster.Shell/tools/ShellContractProbe -c Debug -- taskbar` |
| 系统通知 | Windows 老版 Toast 通道（两行文本，首行加粗）。应用身份由 `HKCU\Software\Classes\AppUserModelId\MaaRacingMaster.Shell`（显示名/图标）+ 进程级 AUMID 承载；不建开始菜单快捷方式 |
| 通知口径 | 正常完成、运行失败、需要更新（非用户点击的收停）、后端进程异常退出提示；用户主动停止、主动关窗不提示；启动前校验失败不提示（工作线程未启动，没有轮次事件） |
| 点击通知 | 不唤起主窗口：通知标为 `background` 激活、不写 `launch`、不注册后台任务/激活器；身份注册不产生可启动目标 |
| 提权形态 | 壳以管理员权限运行；Windows App SDK 的通知接口在提权进程下被禁用，故改用老版 Toast（其显示路径不含该闸门） |
| 自动退出 | 收到 `auto_exit` 后延迟约 1.8s 再关窗，给通知投递留时间；用户主动点关闭仍立即关闭 |

通知文案由 Python 组装（结局 + 步骤名 + 固定文案），壳不认识业务；取不到步骤名时退回标识，不阻断收尾。通知初始化或显示失败只记 stderr 诊断，不阻塞启动与轮次状态。

### 成就解锁的单通道显示

成就解锁与轮次共用事件通道，但**显示走单通道**：窗口激活且未最小化 → 只推 WebView 提示条（`{type:'achievement'}`）；否则只走 `AppNotifications.Show`（标题 + 描述），不再推 WebView。判据是 `Window.Activated` / `Deactivated` 维护的激活态加 `Presenter.State == Minimized`——只看最小化会把「窗口在后台被别的窗口遮住」误判为前台，提示条会推到看不见的地方。`Closing` 期间不弹。

## 应用内更新（自动检查 / 下载 / 提交）

> **住户**：玩家可见的更新行为、跨部件不变量与验证入口。检查/下载/提交的实现细节住在 `UpdateCoordinator.cs` 的类注释；此处只钉「谁决定什么」与「怎么验」。

| 部件 | 决定什么 |
|---|---|
| `UpdateCoordinator` | 渠道与来源顺序、已验证目标、下载事务与提交闸门；检查事务串行化（任意时刻一轮），同世代的手动/自动请求合并在途结果；切渠道取消旧索引并等它退出后放行新检查 |
| `UpdateAutoCheck` | 什么时候问协调器：启动即查，之后按固定间隔（间隔常量住在本文件）；准入（开关 / 运行方式 / 相位）仍由协调器判断 |
| `UpdatePreferences` | 偏好落盘；读改写加锁，渠道/源、提醒标记、自动检查开关三条保存路径互不覆盖字段 |
| `RpcBridge` | `update_*` 固定意图；下载与忽略携带玩家看到的 `revision`，过期即由协调器拒绝 |
| `MainWindow` | 后台检查提交成功后经 `DispatcherQueue` 推 `{type:'update-status'}`；入队回调先核对关窗态与 WebView2 可用性 |

**玩家可见行为**

- 便携安装且自动检查开启：每次启动安排一轮后台检查，应用常开时继续按间隔检查；发现新版本后关于标签亮橙点，已忽略的版本继续隐藏。
- 自动检查全源失败只留日志，已有目标、相位与按钮都保留；手动检查失败如实显示错误，主按钮回到可检查状态（不留在「检查中…」）。
- 设置浮窗可开关后台自动检查，重启回显；关掉后手动检查与切渠道照常可用。

**不变量**

1. 渠道、镜像顺序、已验证目标与下载绑定只由协调器决定。
2. 自动触发仅允许 `idle` / `available` / `up_to_date`；手动检查额外允许 `ready`。
3. 新旧快照按 `revision` 落到同一渲染入口（`renderSnapshot`）；下载与忽略以玩家刚看到的快照为前提。

**验证入口**

```powershell
# 渠道/源设置与世代守卫（本地便携源）
dotnet run --project apps/MaaRacingMaster.Shell/tools/ShellContractProbe -c Debug -- settings
# 自动检查：调度锚点、并发合并、切渠道取消、单镜像短预算、锁占用短路、修订准入、推送回调
dotnet run --project apps/MaaRacingMaster.Shell/tools/ShellContractProbe -c Debug -- auto
# 便携路径：清单签名/兼容闸门/树摘要/暂存/差异检测/交接
dotnet run --project apps/MaaRacingMaster.Shell/tools/ShellContractProbe -c Debug -- portable
# 原生启动器事务演练（换目录 / 无回执超时回滚 / 中断恢复；需管理员）
scripts\release\update_drill.ps1 -PackageZip <真实包.zip> -StubDir <假壳目录> -WorkRoot <空临时目录>
```

静态锁：`tests/test_update_channel_source.py`（渠道/源语义）、`tests/test_update_autocheck.py`（自动检查与并发）、`tests/test_update_artifacts.py`（清单与增量）、`tests/test_frontend_update_panel.py`（前端入口）。后两者在有 dotnet 的环境里会直接驱动探针对应模式，不做「静态全绿但功能没接线」的假通过。

**运行实测结论**

- 用户数据根在 C# 与 Python 两侧都取 `APPDATA` 环境变量：.NET 已知目录 API 不认环境变量重定向，两边口径分叉会让 WebView2 数据与侧车数据落到不同地方。
- 侧车主循环读 stdin，父壳死亡即 EOF 自退，但存在延迟窗口；启动清场因此保留（扫描命令行匹配本程序的侧车，毫秒级终止）。

**边界**：覆盖主壳运行期间的全量/增量更新与启动器回滚；真实应用包的健康确认、跨账号 UAC 与断电场景仍需人工验收。源码运行或绕过根启动器直接运行壳 exe 时拿不到安装根，自动升级不可用，关于页提供手动下载入口。

## 构建坑

| 坑点 | 解决 |
|---|---|
| 手写 `Program.cs` 与 XAML 自动生成 Main 冲突（CS0101） | csproj 加 `DefineConstants=$(DefineConstants);DISABLE_XAML_GENERATED_MAIN` |
| `Application.Start` 回调参数用 `_` 与丢弃赋值冲突（CS0029） | 参数命名 `p` |
| 未打包应用入口样板 | `WinRT.ComWrappersSupport.InitializeComWrappers()` + `DispatcherQueueSynchronizationContext` |

## WebView2 渲染与编译缓存

**现状**：默认 GPU 光栅 + 常规（非隐私）资料分区，浏览器参数不内置任何渲染开关——只有 `MAARM_APP_WEBVIEW_ARGS` 诊断参数与 Debug 调试端口两段追加（`WebView2Runtime.cs`），互不覆盖。

**机制**：GPU 光栅下，GPU 进程对首次遇到的绘制组合现场编译着色器（Skia 程序缓存未命中 → ANGLE 译 D3D），编译被整块瓦片的 `EndRasterCHROMIUM::Flush` 同步串行等待，表现为首访帧停顿几十到两百多毫秒、进场动画被墙钟快过全程（观感「页面瞬间出现」），会话内再访命中内存缓存所以顺滑。Chromium 会把编译结果写进浏览器级的 `GrShaderCache`（Skia 程序）与 `ShaderCache`（ANGLE 程序）两个目录，**下次启动读盘命中就不再编译**。

**关键前提是资料分区**：InPrivate 分区拿到的是内存版 GPU 缓存——缓存文件照样写盘，但下次启动读不命中（trace 里 `GrShaderCache::load` 与 `store` 成对出现，每次都是 miss）。改常规分区后同一份缓存被复用。两个窗口必须同模式（控制选项是控制器级设置，共享环境不会自动传播）。

**实测**（2026-11-24，Edge WebView2 157 / Chromium 157，RTX 4060 Laptop，125% 缩放；指标是点击后连续 rAF 的最大帧间隔，越小越顺）：

| 场景 | 隐私分区（再启动） | 常规分区（预热后启动） | 常规分区（清空缓存后首启） |
|---|---|---|---|
| 数据页首访 | 99.9ms | 22.3ms（与再访同值） | 66.6ms |
| 模块管理弹窗首访 | — | 33.3ms（再访 5.7ms） | — |
| 切页进场（rAF 驱动） | — | p50/p95 5.6ms，最大 16.8ms，无超 33ms 帧 | — |

**边界**：全新安装、WebView2 运行时更新或显卡驱动更新后的第一次启动仍要编译一遍（首访 60–250ms），从第二次启动起复用；清空 `GrShaderCache` / `ShaderCache` 即回到冷态。常规分区会让浏览数据落盘：界面资源全是 `file://`、不进 HTTP 缓存，落盘的主要是 WebView2 运行时组件（Widevine、组件 CRX、Subresource Filter 规则库，随运行时版本一次性下载，合计约 60MB）、按类封顶的 GPU 着色器缓存，以及 KB 级状态文件——常态启动只改写零点几 MB 以内的状态文件，冷态（换运行时 / 换驱动 / 清过缓存）才重写几 MB 着色器缓存，都不按次累积。

**磁盘占用**：浏览器侧文件全部在用户数据目录 `%APPDATA%\MaaRacingMaster\webview2`（Debug 诊断窗口用 `webview2-gui-debug`，组件会在那份里再存一遍），没有开关能把 GPU 缓存单独挪到别处——`--disk-cache-dir` 只管 HTTP 缓存，而界面资源是 `file://`、不经它。目录体积以运行时组件为主（见上），GPU 着色器缓存由 Chromium 在桌面端按每类 6MB 封顶（`--gpu-disk-cache-size-kb` 可再收紧，但缩得太小会频繁淘汰、重新触发编译）；除运行时更新带来的组件下载外，使用中只改写 KB 级状态文件（冷态重编译时才会重写几 MB 着色器缓存）。Crashpad 转储不受这些封顶约束，是目录里唯一能无上限长大的东西（单份可达数十 MB），启动时只留最近 3 份且不超过 7 天。

**首次启动预热**：冷态判定在壳侧——用户数据目录根没有 `.render-warmup.json`、标记里的运行时/壳版本对不上，或两处着色器缓存不足 512KB、条目文件不足 8 个（清过缓存后残留的 data 块不算热缓存）——满足任一条时壳给页面地址追加 `?warmup=1`；前端发 `warmup-done` 后，壳把「运行时版本 + 壳版本 + 时间」写进该标记。遮罩、预热步骤、就绪判据与时限**归前端**，见 [frontend/README.md](./frontend/README.md#首次启动预热遮罩冷启动专用)。实测冷启动预热约 3 秒：模块管理弹窗首访 16.6ms（无预热时 244ms）、环境中心首访最大帧间隔 38.8ms（同会话再开 11.1ms）；数据页首次点击 72ms，缓存已热的启动是 22ms。

**复测**：用下方「源码窗口的 GUI 调试」的 `compare` 命令，`data` 与 `manage` 两个场景各测一次；冷/暖对照可先改名两个缓存目录再启动。

## 源码窗口的 GUI 调试

在 Windows 仓库根运行，使用 Node.js 22 或更高版本。先退出已打开的 MaaRM，启动时按源码模式的正常流程确认 UAC。

```powershell
.\dev-shell.cmd --gui-debug
```

启动器给本次 Debug 窗口分配本机 WebView2 调试端口，验证主页面路径和已加载的 `app.js` 指纹后打印采集命令。调试窗口使用独立的 WebView2 数据目录，业务配置仍按源码模式读取。端口随窗口退出关闭。普通 `dev-shell.cmd` 使用常规 WebView2 目录。

把下面的 `<端口>` 换成启动器显示的端口。保持 MaaRM 前台、退出已有弹窗并回到主控，采集期间保持窗口尺寸和 DPI 一致。

```powershell
# 附加并验证真实页面
node .\apps\MaaRacingMaster.Shell\tools\gui-debug.cjs check <端口>
# 看到「现在操作窗口」后，手动点齿轮，按 Esc 关闭，再打开
node .\apps\MaaRacingMaster.Shell\tools\gui-debug.cjs record <端口> manage
# 自动进入数据页、返回主控、再次进入数据页
node .\apps\MaaRacingMaster.Shell\tools\gui-debug.cjs compare <端口> data
```

`manage` 与 `data` 都支持手动采集和自动对照。测某个入口的冷首访时，用新启动的诊断窗口直接采该入口。同进程中的第二次进入是再访；重新连接采集工具不会重置页面。测另一个入口的冷首访时再启动一个新窗口。

要采集其他交互，把场景参数换成 JSON 文件路径。文件提供三个 CSS 选择器 `trigger`（点击入口）、`region`（采样区域）、`ready`（内容就绪标记）。`compare` 还需 `reset`（返回入口的选择器）或 `"escape": true`（按 Esc 返回），返回后 `region` 须退出布局。若进场动画由外层容器播放，用 `animationRoot` 指向其祖先容器。

**读结果。** 命令打印本机临时目录里的 `timeline.json` 路径。摘要按点击列出后续采样窗口内的首次 rAF、就绪选择器第一次进入布局，以及相邻 rAF 最大间隔。就绪标记在管理模块是首张卡片，在数据页是看板面板。完整记录还包含动画事件、动画时钟、图片 `complete` 状态和浏览器提供的性能条目。DOM 就绪、图片 `complete`、实际可见画面分别衡量布局、加载状态、屏幕呈现。数据页没有可用看板或响应超过采样窗口时，就绪时间为 `null`。

**核对窗口画面。** 已有支持 `gdigrab` 和 `libx264` 的 FFmpeg 时，给 `record` 或 `compare` 追加 `--desktop-video`。录制取桌面画面，请保持窗口无遮挡。画面与 JSON 写入同一临时目录，使用 `desktop.timestamps` 的采集时间与 `summary[].clickEpochMs` 对齐，在视频中确认首次可见变化和连续动画。录制失败时 JSON 会记录缺失原因。录屏和逐帧采样都有开销，可配合一组关闭录屏的采样复核。录制包含屏幕上其他可见内容，分享前请检查。

**排查连接。** 调试开关只对 Debug 壳有效。连接不到、目标缺失或入口指纹不符时，关闭诊断窗口后重新运行源码启动命令，并检查 `shell.log` 中的 WebView2 初始化记录。若窗口能附加但交互不可用，先检查后端是否已连接和当前页面状态。

## sidecar transport 契约（`PythonSidecar.cs`）

| 项 | 实现 |
|---|---|
| 唯一 stdout reader | 一个常驻 `ReaderLoopAsync`，按 `response.id` 匹配 `ConcurrentDictionary<ulong, TCS>` |
| stdin 串行 | `SemaphoreSlim` 写锁 |
| 超时 | `Task.WaitAsync(timeout)`，超时清理 pending，只影响单请求 |
| backend 断开 | reader EOF → 所有 pending 立即抛 `BackendDisconnectedException`；非主动关闭再发 `BackendExited(exitCode)` |
| 主动关闭 | `ShutdownAsync` / `Dispose` 置位；此后的 EOF 不再报后端异常退出 |
| malformed stdout | 忽略并记 stderr，不 crash 整个 IPC |
| stderr drain | 独立 task 持续读，防 OS pipe 填满卡死 Python |
| shutdown | `ShutdownAsync(grace)`：发 shutdown → 等进程自退 → 超时 `Kill(entireProcessTree:true)`；返回退出码，不 Dispose |
| 防孤儿 | `Dispose()` 对存活进程 KillTree |

### sidecar 事件

| 事件 | 负载 | 壳侧动作 |
|---|---|---|
| `round_started` | `{total, first_step}` | 任务栏置不确定进度，轮次状态 → `Running` |
| `round_ended` | `{outcome: completed\|failed\|needs_action\|stopped, step, title, body}` | 任务栏熄灭，状态 → `Settled`；完成/失败/需要更新弹通知，用户主动停止只灭不弹 |
| `auto_exit` | — | 进入 `Closing`，延迟约 1.8s 关窗 |

- 事件负载是 `data` 字段；取用时必须 `Clone()`（解析文档在 reader 循环末释放）。
- `round_started` 在工作线程内发出（与收尾块对称）；`round_ended` 在写完结局之后、`auto_exit` 之前发出，因此壳侧先拿到结局再进入关窗。
- 事件写出失败（壳已断开）只记日志，不影响结局归约、采样器注销与线程槽释放——否则下一轮会被「已在运行」拒绝。
- 后端退出提示按**退出原因**判定（非主动关闭的 EOF），不按退出码；退出码只作诊断信息。轮次状态 `Running` 报「运行中断」，`Settled` / `NoRound` 报「后端进程异常退出」且不提本轮结果；`Closing` 一律不提示。同一进程世代最多一条死亡通知。

### 契约坑点（必记）

| 坑点 | 说明 |
|---|---|
| `JsonDocument` 生命周期 | reader 中 `using var doc` 循环末释放，`SetResult` 必须传 `root.Clone()`（深拷贝），否则调用方访问即 `ObjectDisposedException`；事件负载同理 |
| 老版 Toast 身份 | 未打包程序可用 `HKCU\Software\Classes\AppUserModelId\<AUMID>` + 进程级 AUMID 建立身份（本机实测可显示，无需开始菜单快捷方式）；`ToastNotifier.Setting` 在第一条通知发出前会抛「元素未找到」，不能当可用性门槛 |
| 通知点击 | 只标 `activationType="background"`、不建快捷方式、不注册后台任务/激活器，点击才真正无响应 |
| Python worker 线程退出 | `sys.exit()` 在非主线程只抛 `SystemExit` 不退出进程，必须 `os._exit(n)` |
| Dispose 后访问 Process | `_process.Dispose()` 后访问属性抛「No process is associated」；验证进程存活用 `ProcessId` + `Process.GetProcessById(pid)` 捕获 `ArgumentException` |
| Python 侧 handler 线程 | 必须非 daemon——stdin EOF 后主线程退出会杀 daemon，导致 shutdown 等响应丢失；入口强制 `sys.stdout = _StdoutGuard`（一切误写转 stderr），见 [`core/sidecar.py`](../../maaracing_master/core/sidecar.py) |
