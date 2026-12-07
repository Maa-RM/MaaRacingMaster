# MaaRacingMaster — Code Wiki · core（平台核心层）

> **本文是什么**：`maaracing_master/core/` 的当前实现知识——各模块职责、依赖与持有关系、类索引、core 侧坑点、调试操作。与 `plugins/<id>/CODE_WIKI.md` 同层对称：对象是 core，文档住 core。
> **本文不是什么**：不是项目导航与架构总览（见 [docs/CODE_WIKI.md](../../docs/CODE_WIKI.md)）；不是架构决策的理由与状态（见 [docs/adr/](../../docs/adr/README.md)）；不是 MaaFW 协议口径与红线（见 [docs/MAAFW_GUIDE.md](../../docs/MAAFW_GUIDE.md)）；不是活动域知识（见 `plugins/<id>/CODE_WIKI.md`）；不是 GUI 壳与前端施工事实（见 [apps/MaaRacingMaster.Shell/README.md](../../apps/MaaRacingMaster.Shell/README.md)）。
> **信源等级**：L2 —— 可作「core 现在怎么工作、改它要注意什么」的直接依据；不得作为架构规则（L1）或类、签名、常量的最终依据。
> **继承**：通用协作与信源规则见 [`AGENTS.md`](../../AGENTS.md)；本文只补充 core 特有约束。

## 真源路由

| 信息 | 真源 |
|---|---|
| 主控生命周期与能力门面 | [`core/controller.py`](./controller.py) |
| 光标识别（纯视觉签名剖面，不依赖设备） | [`core/cursor_detector.py`](./cursor_detector.py)（§1.2） |
| 手柄光标趋近与速度模型 | [`core/gamepad_cursor.py`](./gamepad_cursor.py)（§1.2） + [`core/resources/stick_speed_model.json`](./resources/stick_speed_model.json) |
| 帧采集（单生产者） | [`core/wgcap.py`](./wgcap.py)（拓扑为何如此见 [ADR-0003](../../docs/adr/0003-arch-core-运行时拓扑硬约束.md)） |
| 日志级别、通道与落盘形态 | [`core/logger.py`](./logger.py) |
| 能力窄接口与契约 | [`core/capabilities.py`](./capabilities.py) |
| 用户数据目录结构 | [`core/paths.py`](./paths.py) |
| 游戏进程启停（定位安装、直启、等窗口、关闭） | [`core/game_process.py`](./game_process.py)（§1.17） |
| 内置步骤（启动游戏 / 关闭游戏） | [`core/builtin_steps.py`](./builtin_steps.py)（§1.17） |
| 游戏分辨率 720p | [`core/window_utils.py`](./window_utils.py) `resize_game_window_720p`（连接时统一窗口，各插件 ROI / 按钮据此归一化） |
| 文字识别引擎（跨插件共享） | [`core/ocr.py`](./ocr.py)（§1.11：调参、抠图边界与预处理口径的唯一真源） |
| 远程元数据信任边界（公告/版本标记校验、外链目标白名单） | [`core/remote_meta.py`](./remote_meta.py)（§1.12） |
| 安全传输（主机白名单、跳转校验、进度/取消/残片清理） | [`core/download.py`](./download.py)（纯搬字节，不含安装/解压语义） |
| 崩溃层退路（退出类控件回溯到大厅） | [`core/hall_return.py`](./hall_return.py)（§1.24） |
| 文字块选择（筛序、并列策略） | [`core/text_blocks.py`](./text_blocks.py)：未知页兜底与已知文案定位共用的一份判据，差别只有并列策略（弃权 / 取大框） |
| 桥参数契约（`custom_*_param` 内部键；schema 与校验器白名单的共同真源） | [`core/bridge_contract.py`](./bridge_contract.py)（§1.26） |
| MaaFW 对象签名与红线 | [docs/MAAFW_GUIDE.md](../../docs/MAAFW_GUIDE.md) |

***

## 1. 核心模块说明

### 1.1 [controller.py](./controller.py) — 主控编排器

**职责**（v0.14+ 已去流程化，专注生命周期与能力门面）：

- 窗口连接（幂等，仅创建 `Win32Controller`，MAA Tasker/Resource 归活动模块）

- 能力门面 `ActivityContext`（capture / gamepad / debug_renderer 等窄接口 + ExitStack 生命周期托管）

- 模块生命周期（`start_module(module_id, start_from)` 分发到插件 `ActivityModule.start`）

- 点击方式（`real` 前台鼠标 / `bg_winpos` 后台移窗口消息点击 / `bg_cursor` 后台光标瞬移消息点击）与「仅显示意图」开关；「后台(手柄)」方式入口已下线（历史配置迁移为 `bg_winpos`）

- 运行时静音游戏（audio_volume）、急停循环；静音按**运行边界**获取与恢复：整轮只静音一次、记录用户原音量、结束统一恢复，内置步骤与活动模块之间不恢复/再静音。启动/关闭游戏与「关闭后退出程序」仍是任务列表里的内置步骤（见 §1.17），不在这里按开关收尾。**测试口径**：WASAPI 的 COM 会话枚举需要真实音频会话与游戏进程，不做自动化锁（2026-09-01 实测定稿）；控制器侧的重试、原音量记录与恢复有单测看护。

- 虚拟手柄租约管理（`_get_gpad` 懒创建 / `_reset_gpad` / `_destroy_gpad` ctypes 从总线拔除）

**核心类**：`MaaRacingMasterController`

**关键属性**：

| 属性                  | 类型              | 说明                                                  |
| ------------------- | --------------- | --------------------------------------------------- |
| `controller`        | Win32Controller | 游戏窗口控制器（connect 时创建，幂等）                             |
| `ctx`               | ActivityContext | 能力门面（模块经窄接口办事）                                      |
| `active_module`     | ActivityModule  | 当前活动模块                                              |
| `click_mode`        | str             | 点击方式：`real`（前台） / `bg_winpos`（后台·游戏动）/ `bg_cursor`（后台·鼠标动） |
| `intent_mode`       | bool            | 是否仅准星意图（不真实点击）                                      |
| `gamepad_available` | bool            | vgamepad 驱动是否可用（ViGEmBus）                           |
| `module_active`     | bool            | 模块是否在运行                                             |

***

### 1.2 [cursor_detector.py](./cursor_detector.py) + [gamepad_cursor.py](./gamepad_cursor.py) — 光标识别与手柄趋近引擎

**职责摘要**：`cursor_detector` 用签名剖面法纯视觉识别游戏内白色圆盘光标（normal / interactive 两态），不依赖手柄设备；`gamepad_cursor` 在其上叠摇杆-光标速度模型与闭环趋近导航、到位后确认点击（意图模式只导航不确认）。底座与手柄均依赖注入（复用 controller 的 `_gpad` / 模块的 capture），本模块不自建，避免手柄/截图冲突。当前「后台(手柄)」点击方式的 GUI 与 RPC 入口已下线（CLICK_MODES 不再收录，历史配置迁移为 `bg_winpos`），趋近引擎整体保留待复用，识别层因此单独成模块、可独立演进。

> **速度模型真源 = [`core/resources/stick_speed_model.json`](./resources/stick_speed_model.json)**；光标识别三态、连续 P 趋近与速度模型标定的参数均出自该文件。

***

### 1.3 [yolo_detector.py](./yolo_detector.py) — YOLO 检测器

**职责**：

- ONNX Runtime 会话初始化（DirectML 优先 → CPU 回退，不再尝试 CUDA；两种失败原因分开留痕）

- 会话选项按 DirectML 官方要求显式配置：顺序执行、关闭内存模式。**不设 `optimized_model_filepath`**——要求序列化优化图会禁用 DML 的运行期图融合，整图从 1 个融合节点退化为数百个独立节点（本机实测前向 3.5 ms → 6.0 ms）。融合是否生效用 `plugins/infinite_drive/tools/probe_infer.py` 查

- DirectML 内核缓存

- 640×640 letterbox 预处理

- YOLO 输出解析（xywh → xyxy；YOLOv8/11/26 默认导出的张量布局一致）

- **per-class NMS**：按类别分别做非极大值抑制，避免高置信类别压掉相邻类别

- 双阈值输出：正式检测（高置信度，供决策用）+ 全量低阈值检测（供 debug 可视化）

**核心类**：`YOLODetector`

**类别映射与阈值**：检测器为跨活动基础设施，
**类别集由所服务的活动定义**、core 不内置任何游戏的类别名与阈值。类别表默认读模型 ONNX 元数据（Ultralytics 导出的 `names`），
构造参数 `classes` 可显式覆盖（显式给定时校验前置于模型加载，fail-fast）；逐类阈值走
`class_conf`（按类别名键，未覆盖类回退 `conf`）。返回 `(by_class, detections, all_raw_dets)`，
`by_class` 对每个已声明类别有键。**当前使用者**：infinite_drive 感知层
（[`plugins/infinite_drive/CODE_WIKI.md`](../plugins/infinite_drive/CODE_WIKI.md)）。

**坑（测试侧）**：onnxruntime-directml 1.24.4 原生缺陷——任一 session 析构后再对另一
存活 session `run()` 即段错误（CPU provider 无此问题）；多 detector 测试须全部保活至
进程结束（见 `tests/test_yolo_detector.py` 的 `_KEEP_ALIVE`）。生产单实例常驻不触发。

**模型训练 / 导出**：`maaracing_master/plugins/infinite_drive/tools/training/train.py`（Ultralytics yolo11n 微调 → ONNX 候选产物，**默认不覆盖生产权重**，`--promote` 才复制并打印新的尺寸与 SHA256；`model_assets.py` 的清单必须同步改），数据划分与评测见该目录的 `build_dataset_index.py` / `eval_detector.py` / `audit_labels.py`。**模型权重不随发行包分发**：含检测的插件启用时自带并声明 `REQUIRED_ASSETS`。

***

### 1.4 [debug.py](./debug.py) — 调试可视化

**职责**：

- **运行级调试流**：一次运行（队列一轮）共享一条时间线。控制器按运行项开外层作用域，执行器（跳转图 / 模块控制循环）在内部压/弹段；帧序号跨段不重置，段与段之间允许空档。预览不跨**运行项**残留：作用域边界清空；同一运行项内的导航步骤切换保留最后一帧，避免逐段闪空。
- **两档输出**：存盘证据帧（DEBUG 开关）/ PEEP 最小集（画面 + 指针 + 意图 + 段/阶段/帧龄）。两者可独立开关；索引在运行中首次开启 DEBUG 时建立，之后写到运行结束——关开关只停收新帧，已在途的存盘帧仍落索引行，保证文件数 = 索引帧行数。
- **证据帧 / 标注数据 / 视图帧三分**：存盘写**原始像素，不绘制任何东西**；标注由 `_overlay_payload` 解释成纯数据（归一化坐标 + 文案槽位）写进 `frames.jsonl` 的 `overlay` 字段，Studio 回放照它画 canvas；`_render_overlay` 只把同一份 payload 画在**副本**上喂 PEEP，不落盘。解释只有一处，画面与数据不会各说一套。
- **存盘归属由模块声明**：`DEBUG_SAVE`（`on` 默认 / `self` 模块自有取证 / `off`）；`save=self` 时统一流只记段边界，帧仍写模块自己的取证目录（如极速狂飙），不复制第二份。
- **单一 FIFO 承载帧与控制事件**：帧在入队时绑定所属段、阶段与开关状态；控制事件不参与淘汰，队列满只丢最旧的帧；段结束事件排在它所有帧之后，处理到它时清预览。
- **序号与计数口径**：帧序号在运行内从 1 起、跨段不重置；到期计数在真正处理时记（入队后被淘汰/排空丢弃的帧不算到期），闭合恒等式 `frames_due_* = 成功 + 失败` 恒成立。排空超时的剩余帧计入 `pending_at_close` 并写进段结束事件。
- **静止画面**：同一采集帧号不按节拍重复渲染；段切换（开段/弹回外层）后允许同一帧再入队一次，避免静止画面下新段一直停在 gap。
- **单 IO 线程**完成渲染、JPEG 编码与写盘；RPC 只读缓存帧，不重编码；前端按序号去重。
- **索引时间轴**：每条索引事件（帧 / 段边界 / 阶段 / 开关）带 `ts_wall_ns` 与 `ts_mono_ns`；帧行的 `ts_ns` 是采集时刻，事件时间另用双时钟。
- **导航基线**：当前节点、命中模板与分数、命中框、点击意图、手柄指针、帧龄。由跳转图执行器提供，启动游戏进大厅与模块的 UI 步骤共享同一套视图。
- **渲染器只服务视图**：模块可安装 `render_peep` 叠加在 PEEP 基线上；落盘通路不再经过任何渲染器（落盘是证据帧）。渲染器异常只丢这一拍的预览、计 `peep_render_failed`，不影响落盘与索引。
- 旧入口 `save_frame` / `start_session` 已删除；`update_peep` 旧接口仍保留给归档模块（PEEP 兼容缓冲），不参与新协议。

**核心类**：`NavigationDebugger`（流调度 + 基线与旧视图）、`DebugSegment`（段句柄）、`_StreamQueue`（帧/控制事件 FIFO）

**颜色约定（导航侧，BGR）**：

| 颜色  | BGR值           | 含义      |
| --- | ------------- | ------- |
| 红   | (0,0,220)     | 选中的光标   |
| 绿   | (0,200,0)     | 入围光标候选  |
| 紫红  | (255,0,255)   | 拉黑候选    |
| 黑   | (0,0,0)       | 被硬过滤的轮廓 |
| 天蓝  | (235,206,135) | 按钮目标    |
| 青   | (255,255,0)   | 模板匹配框   |

***

### 1.5 [logger.py](./logger.py) — 日志系统

**职责**：

- 内存+文件双写日志；内存缓冲为**有界环形 deque**（容量见 `logger.py` 的 `BUFFER_CAPACITY`），长跑不随日志量增长

- GUI 增量读取用**单调序列号游标**（`get_lines_since(seq, ...)`），环形回绕后不重不漏、落后过多时返回 `truncated`

- **记录头带时间轴身份**：每条记录含 `session`（进程会话编号）、`round`（当前轮次序号）、`run_id`（当前队列轮次，由侧车设置；空闲为 `None`）、`ts`（秒级显示投影）、`ts_wall_ns`（跨文件/对外对表）与 `ts_mono_ns`（算间隔）。身份由 logger 单点持有，调试、流水、性能只消费，不各自生成第二份。

- 落盘**单流全量**：会话编号在进程启动时生成一次；开启日志时在 `logs/<会话>/` 下建 `MaaRM_<会话>.log`（目录已存在则复用，不换会话），各级别按发生顺序写入；伴随产物（玩法流水 `trace/<模块>.jsonl`、性能流 `perf.jsonl`、模块自建 `trace.jsonl`）**共用同一个开关、同放该目录**（玩法/性能写手以会话生命周期监听器跟随开合，模块侧取 `logger.session_dir`，取到 `None` 即表示本次不落盘）。单文件按大小轮转（`MAX_BYTES`/`BACKUP_COUNT`）；**会话目录只增不删**，占用由用户看设置页「调试文件夹」面板的统计后自行清理。**不按级别分档**——诊断是顺序的（「失败之前发生了什么」），按级别切分会切断时序且不可逆：切出的两份文件各自都读不通（DEBUG 档无业务锚点、INFO 档无诊断细节）。级别过滤只发生在读侧（GUI）与导出侧

- 5个日志级别：TRACE < DEBUG < INFO < WARNING < ERROR

- GUI 默认只显示 INFO 及以上

- **通道机制**：`log(channel=...)` 支持按子系统调级（`set_channel_level`/`clear_channel_level`）；`channel=None` 回落 `DEFAULT_CHANNEL`（app）。通道名是不透明字符串，core 不枚举/校验（红线 I7）

- 线程安全：写盘持单句柄 + `Lock`；`close()` 关句柄 flush 尾部

- **会话生命周期协议**（ADR-0010）：开关切换经独立生命周期锁串行（`OPEN→CLOSING→CLOSED`）；关闭先让伴随写手有界排空（`SESSION_DRAIN_TIMEOUT_S`，超时终态化）再关主日志；最近数次收尾状态内存可查（`last_session_close_status`）；`add_session_listener` 注册跟随会话的写手（回调在记录锁外执行，回调内可安全 log）

**全局单例**：`logger = Logger(logs_dir)`

#### 1.5.1 日志分级速查

| 级别      | 用途      | 典型示例                                                           |
| ------- | ------- | -------------------------------------------------------------- |
| TRACE   | 超细节开发追踪 | 中间变量、帧级内部状态、循环内计数器步进                                           |
| DEBUG   | 详细调试信息  | 模板匹配各尺度置信度结果、保存调试图路径、**框架节点生命周期**（`[Pipeline]` 识别成功/动作开始/动作成功）、第 N 次按 B、摇杆方向值（lx,ly）、死区判定细节 |
| INFO    | 关键业务里程碑 | 归位完成、返回主界面、开始循环、本轮完成、导航按钮点击成功、活动循环启动/结束、决策最终输出（如出价决策）。**框架内部节点跳转不算里程碑**，见 DEBUG 行 |
| WARNING | 警告但流程继续 | 截图快速方式失败降级MAA、归位超时、模板不存在、按钮未找到光标丢失、基准测试发现YOLO离群值（P95/P90>1.8×） |
| ERROR   | 错误需关注   | 模板加载失败、连接窗口失败、Pipeline异常、模型文件不存在、手柄创建失败、连续重试耗尽                 |

> **约定**：所有可继续运行的降级/兜底必须打 WARNING（不能静默）。不能恢复的故障打 ERROR 并配合 stop。

> **产出侧约定**（与上一条正交）：**不带结论的行不记**（无 `hit` 的识别、无结果的动作生命周期）、**稳态重复改边沿触发**（逐模板/逐节点未命中只在状态翻转时记一次，命中即重新武装）、**失败链首次必记**（其后按帧节流、成功清链）。判据与取证口径见 [§5.5](#55-日志判据与取证口径)。

> **通道维度**：级别与通道是正交的两件事——级别管「读的时候要不要看」（GUI 默认 INFO 及以上，导出可另设阈值）；通道管「这一行要不要打」（调级）。两者都**不影响写侧**：落盘是单流全量。未设置通道级别时全记录（兼容旧行为）。

#### 1.5.2 组协议（结构化日志，ADR-0007）

环形缓冲存 `(seq, record)`，**记录是唯一事实源**，文件与 GUI 是它的两份投影：

- **事件三型**：`log` / `group_start` / `group_end`。完整字段见 [`Logger._make_record`](logger.py)。同一日志流内按 `seq` 排序，用 `group_id` 关联组事件与正文。
- **业务卡头**：车队经营与极速狂飙在 `group_start.fields.module_name` 提供模块显示名。极速狂飙另带 `fields.round_no`，为本次运行从 1 起的起跑轮号。旧组可直接显示 `title`。未收到开组事件时用占位保留正文。收到 `group_end` 后一次追加其 `outcome` 和整数 `duration_ms`（毫秒）。开组事件的 `running` 只供生命周期使用，卡头运行期间只显示已有身份信息。
- **显示层级**：组内正文仅 `log.fields.layer == "report"` 为汇报，其他行均为细则，包含缺字段的历史正文和宿主 `step` 记录。可选的 `log.fields.report_status` 由生产者提供，级别与正文文本不参与推导。`step` 默认按日志级别收组，步骤执行结果由 `last_step_outcome` 提供。已知 `kind=lifecycle` 的组仍走「其他日志」门槛（ADR-0032）。
- **细则归属**：按 `seq` 挂到同组第一条不早于它的汇报。收组时悬空的细则留在组级折叠，无汇报的组也使用组级折叠。遇到显式 `gap` 或日志流切换时先保留已收到的待归属细则，再清理待配对状态。级别过滤也会造成 `seq` 跳号。缺少收组事件的卡保留已收到的内容与身份信息。
- **可恢复的旧帧告警**：跳转图的两处旧帧 WARNING 随 `log.fields.diagnostic == "capture_stale"` 标识，组内按细则处理。「其他日志」中，同一会话、同一 `run_id` 下连续可见的同类告警可用首条承载后续细则。其他可见行、卡片边界或截断结束本段合并。原始事件仍可复制、导出和取证。真实帧缺失沿故障路径记录。
- **API**：`logger.group(title, kind, channel, *, fields=None)` → `GroupHandle`（`.log()` / `.end(outcome=None)` / `with`）。开组 `fields` 与正文 `fields` 共用净化器。`log(msg, level, channel, *, group_id=, fields=)` 返回 seq。`end` **首调定终态、重复调幂等**（墓碑 + `double_end` 计数）。未知组号降级为无组并计数。跨线程传派发时捕获的 `group_id`。
- **状态模型**：开组即 `running`。`end` 缺省按组内 ERROR/WARNING 自动推导 failure/warning/success。显式 success 可与 has_warning 并存。`Logger.close()` 在内存缓冲区把开着的组补为 `incomplete`。
- **双投影**：文件=全事件流，组以 GH 风格 `::group:: 标题` / `::endgroup:: outcome` 标记（`%`→`%25`、`:`→`%3A`、换行→`%0A`）；GUI 文本行=仅 `log` 事件（`fetch_logs` 过渡期同返 `lines` 与 `events`，含 `next_seq/truncated/gap/schema_version/session_id`）。
- **fields 先净化后入库**：JSON 标量、≤16 键 / 键 32 字符 / 串 200 字符、NaN/Inf→None、敏感键（password/token/secret/api_?key/cookie/authorization）剔除；违规只进 `internal_counters` 不记日志（防递归）、不向业务线程抛异常。
- **channel 是写闸不是组归属**：组事件豁免级别门（结构完整性 > 体量控制，防无头组）；被门掉的行不参与终态推导。
- **插件用法**：模块级 `_tlog/_open_grp/_end_grp` 三函数 + 类上薄包装 + `_log_grp` 句柄槽；`_open_grp/_end_grp` 同时把当前组号同步给 nav 图动作桥与常驻图（派发时刻快照），worker 不读线程局部当前组。跨切面日志（启动前提 / worker 生命周期 / 落盘失败）保持无组，但**必须登记**。
- **归属强制（ADR-0012）**：全仓 INFO+ 的直接日志调用要么显式带 `group_id`，要么命中 [`tests/log_sites.py`](../../tests/log_sites.py) 的站点登记表；登记单元是「文件 + 限定函数 + 消息模板 + 级别」，逐条带理由与内容类别（`phase` / `state` / `cross`），`group_id=None` 显式传参判红。`(级别, 模板)` 在登记表内唯一，作为运行时「级别 + 消息模板」身份的对应前提。机检：`tests/test_log_attribution.py`（含别名 / 循环体 / 新增目录的注入矩阵）。
- **降级分项**：未知或已收尾组号的 `log()` / `end_group()` 仍降级为无组事件并进聚合计数；同时按调用点分项进 `degraded_sites`（跳过 `WRAPPER_FUNCS` 包装器帧，落到首个业务调用点；跳不出时回落「包装器 + 消息前缀」）。只在低频错误路径做帧捕获，热路径零增量。`sidecar.close()` 关闭序：拒绝新任务 → 停止信号 → 有界 join 模块 worker（超时复查仍存活即写 WARNING）→ 关 logger。

***

### 1.6 [window_utils.py](./window_utils.py) — 窗口与手柄检测

**职责**：

- `find_game_hwnd(group_id=None, *, verbose=True)`: 按**窗口标题关键词**找游戏窗口——这是定位的最后一级回退，正常运行走 `controller.locate_game_hwnd()`（接管句柄 → 进程名 → 标题）；`verbose=False` 供轮询重试使用（不逐次打印完整窗口列表，避免启动等待期刷屏）

- `has_physical_controller()`: XInput API 检测物理手柄（xinput1\_4/1\_3/9\_1\_0）

- `hwnd_from_pid()`: EnumWindows 回调按PID找窗口句柄

- `send_window_to_bottom()`: 窗口压到 Z 序最底层（不移动 / 不改尺寸 / 不抢焦点）；`bg_winpos` 点击方式在 `begin_run` 时调用

- `bg_click_window_pos()`: 后台消息点击（游戏动·鼠标不动）——窗口瞬移对齐鼠标 → SendMessage 点击 → finally 复位；最小化 / 最大化拒动，鼠标或落点中心跨屏时拦截

- `bg_click_cursor_pos()`: 后台消息点击（鼠标动·游戏不动）——光标瞬移到目标 → SendMessage 点击 → finally 归位

**窗口查找关键词**："巅峰极速"、"g112"、"Racing Master"

**物理手柄检测**：遍历XInput端口0-3，`XInputGetState(i, buf) == 0` 表示已连接

***

### 1.7 [pipeline_logger.py](./pipeline_logger.py) — MAA Pipeline日志

**职责**：继承 `ContextEventSink`，监听Pipeline节点识别/动作事件，输出中文友好日志。唯一例外是**动作失败**：那是「可继续运行的降级」，按本文 §1.5.1 的约定打 WARNING。

***

### 1.8 [opencv_utf8_patch.py](./opencv_utf8_patch.py) — 中文路径补丁

**职责**：Monkey-patch `cv2.imread`/`cv2.imwrite`，支持中文Windows路径。ASCII路径走原生API，中文路径用 `np.frombuffer`/`cv2.imencode`+Python文件IO绕过。程序启动时import一次即全局生效。

***

### 1.9 [wgcap.py](./wgcap.py) — WGC 持久化后台截图

**职责**：

- Windows Graphics Capture (WGC) 持久化后台截图，替代 MAA FramePool 的同步截图

- 零拷贝帧访问：WGC → D3D11 CopyResource → Map → memoryview → ndarray

- 独立捕获线程，回调驱动帧更新，业务线程无等待获取最新帧

- 客户区裁剪（排除标题栏/边框），支持窗口后台/遮挡/失焦时持续捕获

- 帧元数据追踪：frame\_id, capture\_ts\_ns, source\_timespan, frame\_age

**核心类**：`WgcCapture`

**关键指标**（参考 RTX 4060）：

- `get_latest()` P50 ≈ 3μs（仅引用交换，无拷贝）

- 颜色转换（BGR→RGB）P50 ≈ 0.33ms

- 完整 `_cap()` P50 ≈ 0.5ms

- callback interval P50 ≈ 14ms（\~70Hz 游戏帧率）

- 帧缓存重复率 \~48.5%（正常现象：consumer 比 producer 快）

**架构决策（v4 截图收敛：只留 WGC，无回退通道）**：

- **唯一截图通道 = WGC 中心缓存**（宪法 6「帧只从中心缓存来，引擎永不自截帧」）。`capture.screenshot()` 与 `capture.frame_with_age()` 都只读 `WgcCapture`；采集器未就绪/读帧异常一律返回 None，调用方按"采集链路故障"处理，**不再回退 MAA 同步截图**（回退会造成双时间线：消费者各持不同时刻的帧，且回退路径在调用线程内阻塞等截图）。**有帧但帧龄增长 ≠ 采集故障**：WGC 按画面变化出帧，加载页/后台暂停时画面静止，导航继续复用最后一帧并由步骤总时限兜底；只有 None（采集器已停）才判故障。

- `Win32Controller`（`screencap_method=FramePool`）**仅保留连接校验用途**（`connect()` 里的 `post_connection()`），不再作为任何取帧来源；`ctx.bind_tasker()` 给插件绑的是 `WgcapController`（帧注入控制器），插件侧不得持有同步截图通道。

- GUI 不提供「截图方式」选择。

- 线程安全：锁内仅交换 Python 引用和整数，NumPy 操作在锁外

- 帧所有权：NativeMappedFrame → bytes → ndarray，回调结束后 ndarray 地址复用但仍安全

***

### 1.10 [nav_graph.py](./nav_graph.py) — 导航图层与真源装配

**职责**：多真源文件载入同一张 MAA 图（多目录 → 临时目录 → 一次 `post_pipeline`，同名文件冲突直接拒绝，`_post_pipeline_merged`）；节点/锚点桥（`MaaRM_Template` 模板识别 / `MaaRM_Ocr` 文案定位识别 / `MaaRM_ColorMatch` 颜色取块识别 / `MaaRM_Click` 点击动作，另有 `MaaRM_Input` / `MaaRM_Advance` / `MaaRM_Probe`）；policy 数据面装配（`DetectionPlan`）。`run()` 支持**多个终结点**（`terminals`：节点名 → 结局标签）与**无进展窗口**（`stall_s`，默认不启用、只有启动链传入），判定顺序与心跳口径见函数 docstring；判据归属与实测依据见 §1.17「坑」。

**两段真源（v4 文件形态）**：

- **模块段** = `plugins/<id>/resources/pipeline/<id>*.json`（对局图 + 本模块的入口链与页面锚点，可按业务域分文件）+ `plugins/<id>/resources/policy/<id>.policy.json`（感知/决策数据面）。

- **共用段** = `core/resources/pipeline/*.json`，**当前为空目录不存在**。它能承载的只有**无出口的公共锚点**（一份识别规格）与**公共动作节点**（识别 + 动作、不带出口），由各模块在自己的 `next`/`any_of` 里引用；它**不指向任何模块节点**，"回哪个模块"这条边永远由模块自己声明。
- **宿主自有链** = `core/resources/startup/`（启动步骤的启动链）。它**不是**共用段：有明确终点与业务归属，由 `LaunchGameStep` 显式加载，不并入任何模块的图（ADR-0018）。判据是「谁的生命周期负责它」——启动步骤负责把游戏交付到可用状态，这条链就跟着启动步骤走。

**分界线**：这个元素**是否跨玩法长期共享**（爆炸半径）——是则归 `core/`，否则归 `plugins/<id>/`。与"某个玩法是否从这个按钮进入"无关：大厅里的入口卡片属于该活动的专属知识，即使它物理上长在公共大厅里。

**通电位置（关键契约，不变项）**：

- **图侧原生并入**——多真源文件载入同一张图，模块图可原生引用共用段节点而不必复制一份大厅识别（当前共用段为空，模块图自包含）。

- **检测侧绝不并入**——运行时阶段检测只扫 policy.json `perception.spec` 装配的 `DetectionPlan`（模块自有锚点集），图节点不进每帧检测环。原因：共用段锚点无 `order` → `stage_priority=1000`，一旦进扫描集会在局内帧抢先短路、破坏逐帧等价回归。贴 MAA：首页/入口识别属**导航段**，不进**每帧检测环**。

- **全页面清单的唯一真源 = `<id>.__boot.dwell`**（`recognition.type=Or` 全 stage 信号并集 → `next` 全 dwell 表，`timeout=-1` 未知画面驻留重判）。入口锚点点击后一律 `next: [<id>.__boot.dwell]` 交汇聚重判，不得各自再抄一份清单。

- **版本化用时间表**，不给每个资源挂版本号（`activity_window` / `schedule.json`），与 MAA `activity_pool` 同构。

> 归属由命名空间前缀表达、引用方向红线、"引用"的完整口径与协议为何没有命名空间——权威版见 [MAAFW_GUIDE §5.6](../../docs/MAAFW_GUIDE.md#56-真源组织与分层协议没有命名空间分离只能靠引用方向)；决策与状态见 [ADR-0001](../../docs/adr/0001-arch-global-分层靠引用方向不靠目录.md)。

**回归护栏（校验器）与编辑入口**：见 [tools/pipeline/README.md](../../tools/pipeline/README.md)。桥参数的键集合不写在本文件、也不在各 `schema/custom.*.schema.json` 里，唯一真源是 [`bridge_contract.py`](./bridge_contract.py)（§1.26）；本节各桥 docstring 的「节点参数」列表只是导读，与声明表冲突时以声明表为准。

***

### 1.11 [ocr.py](./ocr.py) — RapidOCR 文字识别引擎（插件间共享底座）

**职责**：单 ROI 抠图 → 预处理（自适应放大 + 轻度对比度增强）→ RapidOCR 推理 → 交出文本（`OcrText`：逐块 `lines` 与合并 `text` 两种取法）。另有整帧通路 `recognize_blocks`（开文本检测，交出 `OcrBlock` 的**文本 + 归一化外框**）与其限域形态 `recognize_blocks_in`（先按 zone 裁图再 det、框映射回整帧——det 的主要 CPU 收益，有位置先验的调用方一律走它），服务「位置未知但必须找到下一个按钮」与「按文案定位」两类场合。**抠图边界、引擎调参（关检测/关方向分类/ORT 线程数/绑核）、预处理口径的唯一真源 = 本模块的常量与 docstring**——具体数值不在本文抄录（可机检数值只写指针，见 [docs/README.md](../../docs/README.md)），要改／要核对请直接读 [ocr.py](./ocr.py)。

**为什么住 core**：插件自包含契约（见 `plugins/<id>/__init__.py`）禁止插件互相 import，跨插件复用的引擎只能在公共层落地。**今天的使用者**：infinite_drive 的 HUD 读数与插件自带离线探针（单 ROI 通路）、启动链的未知页面兜底（整帧限域通路）、`MaaRM_Ocr` 文案定位桥（§1.10，透明底/换肤锚点用）。整帧检测的引擎实例是**进程内单例**（`get_det_engine`，det 模型常驻几十 MB，多消费者共享一份）。

**分工**：「文本怎么解释」（金额解析、数蛋计数、记分口径）属领域知识，留在各业务层，不上提 core。

**两条通路的预算完全不同，参数不可互换**：单 ROI 通路关 det（每帧多 ROI，压到毫秒级）；整帧通路开 det（要框，约秒级）。整帧通路按需懒加载**独立引擎实例**，只在「已知页面全都不匹配」时调用——把它挪进高频循环会直接打爆帧预算。

**坑点**：

| 坑点 | 说明 |
| --- | --- |
| 关 det 的口径必须保住 | 单 ROI 通路的 ROI 全是固定 HUD 文字框，关文本检测是性能前提（det 占单 ROI 耗时的绝对大头，开关两个取值差两个数量级）；把它换回默认值会直接打爆每帧读数预算。关方向分类同理。二者**不是可随意调的性能旋钮**，实测依据写在 [ocr.py](./ocr.py) 对应常量注释里 |
| 整帧通路不要试「缩小输入加速」 | det 内部按 `limit_side_len` 归一，把帧缩到一半再喂不减少计算量（实测同量级）；真正的旋钮是 `limit_side_len` 与 ORT 线程数，实测组合写在 `BLOCK_DET_*` 注释里 |
| 绑核必须在引擎构造前 | `_pin_to_p_cores()` 只在 ORT 线程池创建之前调用才有意义（worker 线程创建后继承进程亲和性）；引擎已构造再绑核是空动作。失败按 WARNING 降级——绑核失败必须可见，不得记 DEBUG |
| 通道序只走 image_io | 本模块对外收 RGB（标准语义），交 RapidOCR 前由 [`image_io.to_bgr`](./image_io.py) 翻一次；不要在 OCR 侧自写切片翻转（通道写反在灰白画面上看不出来） |
| 抠图边界是 int 截断 | x1/y1/x2/y2 一律 `int()` 截断后夹紧到帧内，**不是** floor/ceil 式换算——边界差一个像素就换掉喂给模型的像素，识别文本随之漂移，而下游把读数当稳定值用。边界与语义由 `tests/test_core_ocr.py` 机检 |
| 引擎懒加载 + 失败固化 | `rapidocr` 在函数内导入（模块导入期不拉重依赖）；加载失败置 `_engine_failed`、不再重试，识别返回 None 不抛——调用方按「引擎不可用」降级，不得改成抛异常 |

**配套层：[advance.py](./advance.py)（`MaaRM_Advance`）**——未知页文字通路的唯一消费者与判定层。
它在文字块之上只做一件事：从「画面里所有字」里挑出「该点的那一个」，把框交给 `MaaRM_Click`。
用途是**未知页面兜底**：导航图是「一页一模板一节点」，版本更新一次换掉一批界面时枚举追不上，
而文案（继续 / 进入 / 领取 / 点击屏幕继续）比皮肤稳定。四条误点防护（下半屏搜索区、
白名单 + 文案长度上限、黑名单、**同序并列弃权**）是它存在的条件，不是可调项。
黑名单的真源只有 `DEFAULT_BLOCKLIST` 一处：节点里写 `blocklist` 会**整体覆盖**默认值
（旧词表把新增条目全部作废，校验器硬拦），要加词就补默认值。规则单测在
[`tests/test_core_advance.py`](../../tests/test_core_advance.py)，其中「高风险按钮文案覆盖」
一项以 `tests/fixtures/button_texts_high_risk.json` 为准（取自游戏本地化表；花货币与下注族
必须 100% 被黑名单拦下），zone 接缝在
[`tests/test_advance_zone.py`](../../tests/test_advance_zone.py)（裁剪与坐标映射的语义锁
随引擎件住 [`tests/test_core_ocr.py`](../../tests/test_core_ocr.py)）。检测输入先按 `zone` 裁图
（下半屏约 0.5s/次，档位与实测见 `ocr.py` 的 `BLOCK_DET_*`）；入场点是启动链与无限驾驶的
偶发弹窗兜底，两条都必须限频——启动链挂节流门（见
`core/resources/startup/README.md`），无限驾驶按秒级间隔调用。想推广到别的链，先答
「那条链的节拍扛不扛得住一次半屏检测」。

***

### 1.12 [remote_meta.py](./remote_meta.py) — 远程元数据信任边界

**职责摘要**：判定「远程拿到的公告 / 版本标记字段能不能信、能信到什么程度」，并把「打开外链」
收敛成一张逻辑目标表。不做网络、不碰渲染。

| 出口 | 作用 |
| --- | --- |
| `parse_announcement(data)` | 公告 payload → 归一化 dict；必填字段不合规返回 `None`（整条作废） |
| `parse_release(data)` | 版本标记 payload → `{tag, published_at, download_url}`；tag 不合规返回 `None`（该源不可用） |
| `EXTERNAL_TARGETS` | 外链逻辑目标 → 官方地址（`home` / `issue` / `docs` / `release` / `release_all` / `release_cnb` / `vigembus` / `noto_font` / `webview2`） |
| `resolve_download_page(source, channel)` | 手动下载页：按下载源与版本渠道选官方发布页；非法/缺失值回默认 cnb / stable |
| `is_official_url` / `is_openable_url` | 远程数据可携带的链接白名单 / 交给浏览器前的最终放行判据 |
| `is_date` / `is_expired` | 严格日期判定与过期比较 |

**接法**：`sidecar.check_update` / `fetch_announcement` 的**每个源都过同一个校验器**（不合规即跳过
该源、继续 fallback）；公告地址记进 `SidecarService._remote_urls`，由 `open_external_url` 按目标名
`announcement` 取用；下载页按请求里的 `source` / `channel` 两个枚举现算（CNB 列表 / GitHub
latest 或全量列表）——前端只报「打开哪个目标 + 两个枚举」，不报「打开哪里」。字段级
规范（必填/可选、长度、域白名单）真源在 [`docs/announcement.md`](../../docs/announcement.md)。

| 坑点 | 说明 |
| --- | --- |
| 必须只依赖标准库 | sidecar 的导入链拉 cv2 / maa / vgamepad，挂在那边的校验逻辑在 Linux CI 上只能整文件 SKIP。本模块保持零重依赖，测试才在 CI 真跑 |
| 内容像 HTML 不是本层的判据 | 本层只管字段形状；防 XSS 靠渲染层 `textContent`。在这里加「过滤尖括号」的假防线，只会掩盖真防线失效 |
| 动作型字段从严、展示型字段从宽 | `url` / `download_url` 一旦被采信就有副作用（打开浏览器），不合规必须清空；`published_at` 格式不对只省略，不牵连整条更新提示 |
| 白名单按路径**段边界**比对 | 纯 `startswith` 会把 `/MaaRacingMaster-evil` 放行；`is_official_url` 用 `== 前缀` 或 `前缀 + "/"` 判定 |
| 仓库 slug 只有一份 | `GITHUB_REPO` 同时喂官方地址表、链接白名单与 sidecar 的更新源 URL；CNB 站点路径是另一个常量 `CNB_REPO`（两边命名不同源，不能推导），发布标记与 raw 地址都引它——各写一遍就是白名单静默失效 |

**机检**：[`tests/test_remote_meta.py`](../../tests/test_remote_meta.py)（字段口径 + 仓库实际投放数据）、
[`tests/test_sidecar_external_rpc.py`](../../tests/test_sidecar_external_rpc.py)（端到端：构造出的恶意数据
最终有没有被交给浏览器）、[`tests/test_frontend_remote_render.py`](../../tests/test_frontend_remote_render.py)
（前端渲染路径静态锁）。

### 1.13 [trace_sink.py](./trace_sink.py) — 玩法流水汇（ADR-0010）

**职责**：模块声明的异步 JSONL 写手，落点随日志会话目录（`trace/<模块>.jsonl`）。

- 模块面：`get_trace_sink("<模块>")` 注册一次；`set_run_id` / `begin_stage` / `append(row)` / `end_stage` / `flush`。append 不做文件 I/O（序列化 + 尺寸判定 + 有界入队）；接线形态见归档 speedrush `_build_control_chain`（`plugins/_archive/speedrush/module.py`）
- 序号在会话生命周期内单调（`run_id` 变更不重置、换会话归零）；丢弃以带内 `gap` 行表达（非连续拆多区间、按逻辑序定位）；阶段边界为受保护控制行（满员合并「结束→开始」或显式拒收）；`flush`/`close` 是纯同步屏障不占序号
- 关闭由会话生命周期屏障驱动（不走队列、不可被拒收）；超时/IO 失败终态化，文件尾三态 `end`/`close_incomplete`/无标记；硬杀损失=最后写入位置+未落队列
- `validate_trace_file(path)`：离线校验器（序号连续性/gap 语义/头尾规则），验收与探针共用

### 1.14 [perf_sampler.py](./perf_sampler.py) — 性能采样器（ADR-0010）

**职责**：系统/进程资源快照的常驻采集与落盘（`logs/<会话>/perf.jsonl`，日志开关管辖）。

- 三方供数：core 采样器→资源面（系统/受管进程 CPU/内存——自身 + 模拟器家族进程嗅探；GPU 见下条）；模块→领域行（按 `PERF_ROWS` 声明上报，取值口 `read_perf_snapshot` 只给值、不自判等级，校验与判级见 §1.15）；sidecar→聚合（`build_perf_payload`，`schema_version=3`：领域面是**行数组**而非模块自定义字典；载荷带 `sample_id`，面板据此只在采样号变化时推进走势图，避免 4Hz 轮询把 1Hz 采样塞成平线；不可用显式 `available=False`）
- **GPU 两个来源**：主源是系统 GPU 引擎计数器（[`gpu_counters.py`](./gpu_counters.py)，PDH `\GPU Engine(*)\Utilization Percentage`，ctypes 直调零依赖）——与厂商无关（NVIDIA / AMD / Intel 核显都有实例），每拍读一次，给出 `util_pct`（每个引擎把所有进程求和后取最忙的那个，引擎并行不能相加）与 `prog_pct`（本进程各引擎之和，截到 100）；`nvidia-smi` 降级为补充源，每 `gpu_every` 拍跑一次只为拿显卡名与显存，其 `util_pct` 在计数器不可用时兜底。计数器建不起来就永久放弃（`_gpu_counters_dead`），不影响其余采样面；注入点 `gpu_counters`（传对象即用它、传 `False` 关闭）供单测隔离本机硬件。
- **领域面取值口**：`set_domain_reader(reader)` 由 sidecar 在整轮运行期间注册、结束注销；采样器只持一个可调用对象，**不认识任何模块**（分层红线）。每拍读一次引用（换模块自动跟随），取值口违约抛异常 → 样本记 `domain_error`、资源面照常；单拍取值超 `DOMAIN_SLOW_MS`（5ms）告警并 60 秒节流——契约要求取值纯读常数时间，超线说明模块在采样线程里干了别的事。
- **样本三面各自计时**：`sample_id` 与时间戳取 tick 开始那一刻，`cost_ms{sys,procs,gpu,domain,threads,total}` 记各面耗时——三面不是同一瞬间的快照，记偏移才能判断「这一拍慢在哪一面」，而不是把时间差当采样误差。
- **线程段**（§1.16）：每拍带 `threads{rows,total_pct,unattributed_pct,hidden}`，标签由 `set_thread_labels` 随模块走。`unattributed_pct` = 进程占用 − 清单合计，**不是采样误差**，是生命周期短于采样周期的线程与原生线程池在采样粒度上不可归因的那部分；面板不解释，样本里留着供排查。
- 落盘三档：低频背景（每 N 样本）/ 事件倾倒（模块 `record_event` 报事件，前后窗样本补落，每样本只写一次——sample_id 唯一、重叠窗口去重；窗口被会话关闭中断记 incomplete）/ 收尾全量（可配关）
- **写盘失败状态机**：失败记待补区间（相邻区间合并）+ 累计/连续计数；下一拍**优先**补写 `persist_gap` 标记，标记成功后**继续写当前样本**（只补标记就收工会留下「状态已恢复、样本凭空消失」的假象）；收尾最后试一次，仍失败则关闭摘要 `ok=False` 并带区间。计数经 `stats()` 暴露。
- **断档可见**：`snapshot()` 带 `age_s`（距最新样本秒数）与 `stalled`（`STALL_TICKS`＝3 拍没更新）；sidecar 每轮读快照时判，进入/退出各报一条日志，不按 4Hz 刷屏。判据只能由**外部观察者**做——卡住的采样线程喊不出「我卡住了」，自己写的告警也发不出去。只在「本该在采」时判：会话关闭后不再更新是正常的。恢复后的第一条样本自带 `gap_ms`（缺口时长）——时间轴有洞必须自己说，否则事后按样本号等距推算会得出「那段时间很平稳」的错误结论，其实是根本没采。
- `ensure_perf_sampler_started()`：幂等启动 + 绑定会话生命周期（sidecar 主入口与事件消费方共用）；环随会话切换重置，关闸期样本不进新会话文件
- psutil `cpu_percent` 启动即基线初始化（首个非阻塞读数无意义）；单拍指标构建异常降级为带 error 的样本，不拖垮采样线程
- **已知代价：GPU 驱动查询会阻塞这一拍**。`nvidia-smi` 每 `gpu_every` 拍跑一次，真机实测单次 78–94ms——那一拍整体推迟，`cost_ms["gpu"]` 就是这个值。采样周期 1s 时占比 <10%，不影响读数。计数器那一路是本地 API（真机约 600 个实例、单次几毫秒），不构成瓶颈。

### 1.15 [perf_contract.py](./perf_contract.py) — 性能面板契约（声明校验与取值规范化）

**职责**：把「模块报什么」与「core 怎么认」分开——模块在类上声明行，core 按声明校验、判级、格式化。纯函数、无状态、**不认识任何模块**（分层红线：通用层不指向业务）。

**声明面**（模块类属性，空默认定义在 `base.ActivityModule`）：

| 属性 | 作用 |
|---|---|
| `PERF_CONTRACT` | 声明契约版本；与 core 的版本不等 → 领域面整体不显示（资源面照常），不猜旧格式 |
| `PERF_ROWS` | 行声明：`key` / `label` / `kind` / `stat` / `category` / `precision` / 阈值 / `hint` |
| `THREAD_LABELS` | 线程名 → 中文别名；**线程本身由 core 嗅探**，模块只能贴标签 |

闭集：`kind` 五值（rate / ratio / duration / count / state）锁死单位与合法域，模块不能自带单位串；`stat` 两值（`instant` / `p50_gap_inverse`）只对 rate，非 rate 声明即整行拒绝；`category` 两档（player 常显 / diagnostic 默认收起，**两者都常驻采集与落盘**）。

**两层校验**：

- 声明期 `validate_rows`：不合规**整行拒绝**并给出原因——key 严格 snake_case 正则（拒 `tick__rate`/`tick_rate_`）、label 四步（类型 → 含中文 → 截断 8 字 → **截断后复核仍含中文**）、阈值成对且方向与 kind 一致、`stat` 必填/禁用、core 保留名、行数上限见 `perf_contract.py`。`precision` 越界与 `hint` 超长**只降级不拒绝**（只影响显示）。
- 运行期 `normalize`：五道闸——类型（拒布尔与非 `Real`，用 `numbers.Real` 而非 `(int, float)` 以接纳 numpy 标量）→ 有限（拒 NaN/±inf；**NaN 的真实危害是判级**：`nan < 阈值` 恒 False，会一路判成 ok）→ 合法域（越界**拒绝不夹紧**，夹紧会把「单位错了」伪装成「满载」）→ 判级 → 显示。逐行异常隔离：单行任何意外只让该行 `invalid`，不牵连同批。

**缺失即缺失**：没给值 → `value=None` + `reason`，面板一律显示「—」，不填 0、不夹紧、不复用上一次的值。原因闭集四值（`REASONS`）：`not_reported`（声明了本轮没给）/ `invalid`（类型不对、非有限、状态文本无效）/ `out_of_range`（越界）/ `read_error`（取值口抛异常）。四者都显示「—」，但日志里可区分「模块没数据」与「监控没取到」。

**保留名**：`RESERVED_KEYS = cpu / sys / gpu / procs / threads / meta`——core 资源面的键，模块声明即整行拒绝。行数上限见 `perf_contract.py`。

**判级权二分**：数值类归 core（阈值来自声明；**两个阈值都不给 = 不判级**，恒 ok、不染色、不进卡片右上角健康度——逼没有好坏之分的量编阈值，假阈值会触发假告警）；状态类归模块（业务语义阈值表达不了），但 `state` **不参与跨模块健康聚合**（core 验证不了自报等级）。

`state.text` 五步不可换序：类型 → 换行/控制字符折空格 → 截断 24 字 → **对规范化后的结果**查非空非纯空白 → 保留。第 4 步放在后面是关键：`"\x00\x01"` 原始不算空白、折完却成空白，校验对象必须与显示对象是同一个。文本无效整条失效（等级坏了文本还在能读，文本没了只剩空徽章比「—」更误导）。

**开发期强制力**：模块测试直接 import `validate_rows` 断言自己的声明，不合规在提交前就红——这是唯一不依赖「core 认识某个模块」的强制手段。三轮审查的结论已折入本节；过程记录不入库。

**面板只读采样器快照**：`get_status` 不再直接问模块，取 `perf_sampler.snapshot()` 的 `domain` 段——面板看到的与 `perf.jsonl` 记下的是同一份数据（单一采集时钟、单一写手）。代价是数字最多滞后一个采样周期，换的是「看到的＝记下的」。

### 1.16 [thread_probe.py](./thread_probe.py) — 线程段（时间、身份、心跳）

**职责**：给性能样本供线程清单——每个线程的 CPU 占用、心跳频率、中文别名。纯统计，不认识任何业务模块（标签由外部塞进来）。

**为什么直调 Win32**：psutil 的线程接口本机实测一轮 60–90 毫秒，且**不释放 GIL**——按秒采集会把同进程其它 Python 线程一起冻住（60Hz 心跳出现 90ms 空档）。直调 `GetThreadTimes` 一轮 0.05 毫秒（10 线程），心跳抖动 <1ms。同口径的 Win32 直调先例见 `cpu_time.py`（已随鉴宝插件下沉到归档区）。

**身份 = `(tid, 创建时间)`**：线程名会重名、tid 会被系统复用，两者都不是身份。创建时间取 `GetThreadTimes` 的第一个出参——与 CPU 时间同一次调用，零额外开销。创建时间变了即判为新线程，旧基线作废、不继承历史。

**清单三条过滤**（否则面板会被噪声淹没）：

| 规则 | 理由 |
|---|---|
| `Thread-N` 默认名不收 | 解释器起的名字不是模块起的，进清单只是噪声 |
| 只收活过一个采样周期的线程 | 每帧新建即退的并行计算线程（深度链找边/栅格）存活几毫秒，1 秒采样见不到第二次，天然被挡；首次看到只记基线不输出 |
| 条数上限按占用排序 | 超出的合并为 `hidden` 计数，面板显示「其余 N 个未列出」；上限见 `thread_probe.py` |

**心跳**：模块工作线程每转一圈调 `beat()`（无参、无锁、无分配），core 按 `(tid, 创建时间)` 差分算 Hz。没调过的线程给 `None`（显示「—」）而不是 0——0 的含义是「调过但现在停了」，两者诊断意义不同。

**已知边界**：同一 tid 若在同一个时钟刻度内退出又新建，会被判为同一身份。这类情形**检测不到**，只能靠下游信号发现——心跳差分出负值时把该线程降级为「身份未知」（不绑标签、不算频率），而不是修正数字硬算。

**已知盲区：原生线程池看不见**。没有 Python 线程名的线程（onnxruntime 推理池、OpenCV 工作线程）不在 `threading.enumerate()` 里，清单天然看不到它们。真机一局实测：运行期间 Python 线程合计 189%，进程实际占用 525%，**未归因 335%（占 64%）——大头正是推理线程池**。所以「未归因占用」不是噪声指标，它现在是最大的那块开销的唯一痕迹。补它需要独立线程低频扫系统线程表（`Toolhelp32Snapshot` 单次 58ms，放采样线程里会把采样卡住），属另案。

非 Windows：`thread_times` 恒返回 `None`，清单里线程只有名字没有占用，不崩。

***

### 1.17 [game_process.py](./game_process.py) + [builtin_steps.py](./builtin_steps.py) — 游戏进程与内置步骤（ADR-0013 / ADR-0018）

**game_process.py（进程原语）**：

- **定位安装**：读官方启动器的 `%LOCALAPPDATA%\RacingMaster\CN\config\config.ini` 的 `game_dir`，拼出主程序 `g112/Binaries/Win64/g112-Win64-Shipping.exe`；只读别人的配置、不猜多个候选路径——猜出来的路径填进界面比留空更糟。
- **直启**：参数与官方启动器实测命令行逐字一致（`-nosound -nohmd --MuMuLauncher -noexceptionhandler -Hdd -force_load_content`）；拉起时带 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`——这两个标志只管控制台与进程组归属，**不改父子关系**，壳侧强杀后端进程树时这里拉起的进程照样在树里被带走。
- **找窗口按进程名，不按标题**：启动器窗口标题同样是「巅峰极速」，标题匹配会认错窗口；同名进程多窗口时取面积最大的。
- **关闭**：句柄优先（`terminate_process_by_hwnd` 返回 taskkill 退出码），失败按进程名兜底（`TerminateProcess`，返回（结束数, 拒绝访问数））；`close_game` 给结构化终态 `CloseResult`：`closed` / `not_running` / `no_window` / `denied` / `unknown`，只有前两者算 `confirmed`。失败不抛异常（关闭失败要能在日志里看见原因），但必须能判出「没确认关掉」——权限不足与结果未知都不得冒充成功。正式包与启动器都 `requireAdministrator`、游戏由它们拉起（同权限），玩家路径上「关不掉」主要出现在开发态直跑（未提权）与进程受更高权限或反作弊保护时。
- **启动器搬运工**（实测结论；探针随实验退役、未进 master，条件与读数即本条）：启动器把版本比对结论写进本地日志 `%LOCALAPPDATA%\RacingMaster\CN\Log.txt`（`_LauncherLogTail` 只采本轮拉起后新写入的行：已读部分被改写或文件换新即判为新会话、从头读，日志拉起前不存在与同进程续写都按增量读）；`Final download config:` 下一行 JSON 的 `update_list` 空=可直启（无需更新或补丁刚装好）、非空=待更新，两种情形同一信号；检查在拉起后 ~5-6.4s 落地、主窗口 ~8.5-9.4s 才出现——先拿结论再决定关不关，即可无窗静默检查。启动器**要求管理员提权**（裸 Popen 740，回退必须走 `spawn_launcher` 的提权路径）；`SW_HIDE`/`b_hide`/`b_background`/`b_silent` 等一切隐藏手段都无效，CLI 仅 `--dygame`/`--restart`，无官方轻量检查入口——**整程序短跑就是运行官方检查代码的唯一官方方式**。Ready 后不自动拉游戏。跨权限时 WM_CLOSE/点击被 UIPI 拦截，`close_launcher`/`click_launcher_update_button` 如实降级不硬闯。

**builtin_steps.py（步骤契约）**：`ID / NAME / DEFAULT_CONFIG / COVER / required_resources(config) / run(config, stop_event, log, session)`，只需「跑一次、可被停止」。`COVER` 是封面文件名（相对 `core/resources/`，见 §1.18）。两个步骤：

| 步骤 | 配置面 | 行为要点 |
|---|---|---|
| `launch_game` | `path`（空=自动探测）、`args`、`auto_update`、`timeout_s`、`hall_timeout_s` | 已在运行则不拉第二个进程，接管现有窗口（先按默认主程序进程名认窗口，**不依赖安装路径**；进程在而窗口未到时等到超时，不放行无窗口状态）；**启动前置跑启动器检查闸门**（见下）；等窗口超时改走官方启动器再等一轮；随后加载启动链走到可交付的大厅状态 |
| `close_game` | `exit_app` | 关进程后清掉窗口句柄（下次运行重新定位）；按 `CloseResult` 落 `completed`（closed / not_running）、`skipped`（no_window，没有可关目标）、`failed`（denied / unknown）。`exit_app` 只在 `confirmed` 时请求本轮结束后退出本程序；未确认关闭记 WARNING 并取消退出，本程序留在前台 |

**配置面只放用户能决定的事**（ADR-0020）：怎么起进程、起不来时怎么办、窗口怎么认，都是步骤自己的实现，不进面板；面板上只有路径、参数、自动更新开关与两个时限。

**启动器检查闸门**（游戏不在运行时才走）：拉起官方启动器→只读其日志拿比对结论→分流。**日志游标在拉起之前取**：启动器可能在拉起函数返回前就写完版本行与自更新状态行（自更新路径尤其快），晚取会被当旧日志丢掉、检查白等满窗口。壳本身管理员运行（app.manifest `requireAdministrator`），拉提权启动器零 UAC，检查每次启动都做、不缓存。**检查结论按启动器日志分三种**（截图、窗口标题、按钮外观都不足以区分）：拿到补丁清单（`Final download config` 的下一行 JSON）/ 启动器**自身**版本过旧（进了 `LaunchStateEnum.UpdateLauncher`）/ 补丁清单取不到（`get patch list exception`）。后两种不再压成同一个「检查失败」：自更新是死路——它不会产出补丁清单，等再久也没用，结局 `launcher_update`、提示点启动器右下角的「启动器更新」；清单异常可重试，按 `failed` 收并提示稍后重试。**启动器已在运行时先重启再查**（玩家先手动开了它）：此时再拉的那份不写本轮日志（真机复现：启动器开着时检查必然超时），本轮日志增量里等不到结论——先优雅关闭再重拉一份，新会话的日志才能被本轮读到；关不掉（权限不足）才跳过检查沿用直启。无需更新→出窗前静默关闭启动器、直启；需要更新→开关开=出窗后代点「更新游戏」、等 Ready 关启动器续跑直启，开关关=留下启动器页面、本轮以结局 `needs_update` 收停（侧车队列记「已停止」不记「失败」，但轮次结局报 `needs_action`、壳侧发「需要更新游戏」通知——用户可能早已忘了自己关过自动更新，非点击收停一律提示）。检查不可用（无启动器 / 授权被拒 / 已在运行但关不掉）降级沿用直启，不阻断；**检查本身没完成**（检查时限 `LaunchGameStep._CHECK_WAIT_S` 内既没写出结论也没进自更新状态 / 代点前等不到启动器窗口 / 更新按钮投递失败 / 补丁超时）同样留下启动器页面交人工，但这不是「按设计收停」——按结局 `failed` 收，壳侧发「运行失败」通知。环境开关 `MAARM_APP_LAUNCHER_CHECK=0` 可整体跳过（测试默认关闭）。

**启动链**（ADR-0018、ADR-0031）：真源 `core/resources/startup/pipeline.json` + `image/`，由启动步骤**显式加载**，不进 `core/resources/pipeline/`（那个目录会被所有模块的导航图自动并入）。入口 `startup.boot`；**终点两个**：`startup.done`（交付大厅）与 `startup.restart.confirm`（补丁日的计划内重启，见下）。汇聚与三个确认节点的候选表都是「已知弹窗 → 登录页 → 下一个确认」，因此确认窗口内弹窗优先规则持续生效。完成判据是「已知覆盖层清理后的大厅状态」连续三轮，不保证识别未知覆盖层。节点表与阈值以真源为准，本文不复述。

**补丁日的计划内重启**（真机补丁日实测）：客户端合并完补丁包会弹「本次更新需要重启游戏，请重新启动。」，点「确认」等于结束进程。这条提示以前落进文字兜底（`startup.advance` 白名单含「确认」），被当普通推进按钮点掉，1s 后采集断、2s 判基础设施故障。现在由 `startup.restart.confirm` 一个节点专管：`And` 要求**同一帧**认到整句正文与紧贴其下的按钮（`box_index` 取按钮框），点击 `wait_after_ms=0`，**节点自己就是终点**（无 `next`、无 `post_delay`）——框架点完不再取帧，进程 1~2s 退出不会把收尾判成采集断开。兜底门 `startup.advance.gate` 等完节流延时后的第一跳也先查它：提示可能正是在那 1.2 秒里才弹出来。`run(terminals=...)` 把这个终点映射成 `restart_pending`，启动步骤随后「等旧进程退出 → 清句柄 → 重拉 → 重接链路 → 再跑一遍启动图」，只接一次。

**两条路径，都不由配置决定**：

| 条件 | 行为 | 步骤结果 |
|---|---|---|
| 仅显示意图 | 起进程、交窗口，但不建连接/不开采集/不加载图 | `skipped`（队列显示「已跳过」） |
| 需要更新且未开自动更新 | 留下启动器页面，不拉游戏 | `needs_update`（队列显示「已停止」，整轮收停，弹「需要更新游戏」通知） |
| 启动器自身版本过旧 | 留下启动器页面，不拉游戏 | `launcher_update`（同样收停，但通知指向启动器自己的「启动器更新」按钮；重试无用） |
| 启动器检查没完成（超时 / 代点失败 / 补丁超时） | 留下启动器页面，不拉游戏 | `failed`（队列显示「失败」，壳侧发通知） |
| 补丁日客户端要求重启 | 点掉提示（这是按设计的一步）→ 等旧进程退出 → 重拉 → 重跑启动图 | 不单独收停；第二程照常判 `completed` / `failed`，只接一次 |
| 其余 | 跑启动链 | 按导航结局映射为 `completed` / `stopped` / `failed` / `stalled` / `window_closed` |

资源需求与业务结果分开判定，不互相推导：仅显示意图既得到空资源集，也不算完成。

**为什么不是插件、也不是活动模块**：见 [ADR-0013](../../docs/adr/0013-ownership-core-内置步骤与游戏进程归属.md)。一句话——活动模块的契约（阶段/断点/有效期/性能行/自带资源）这两件事一样都没有；而进程启停不属于任何玩法。

**坑**：

- 步骤与模块共用任务列表，所以队列 id 校验、配置槽、断点拒绝、资源徽标都要按「两种种类」分支；断点对步骤直接拒绝（没有阶段可断）。
- **停止信号在受理时清**：侧车 `start` 受理锁内调 `clear_run_requests()` 清手动停止/停止信号/退出请求（与 worker 创建同一临界区）；`begin_run()` 与项入口都不再清——worker 启动后再清会吞掉受理与执行之间到达的停止。项入口只在没有手动停止时清 `stop_event`：上一项"到限自动停止"不泄漏到下一项，两项之间按下的手动停止保留到整轮结束（侧车在下一项启动前中止）。
- **`execution_active` 不是 `_running`**：步骤执行期置 `_step_active`（`run_builtin_step` 的 try/finally），`sleep`、急停与 GUI“运行中”判据都看两者的或。`_running` 与 `module_active` 的语义不变——借用它会让看板语义错位。这条对**所有**内置步骤生效。
- **资源所有权三层**（ADR-0018 §5）：窗口连接 / 截图采集 / 虚拟手柄设备 / ActivityContext 归控制器，会话（`StepSession`）只独占导航图；手柄借的是租约，归还租约不等于允许销毁设备。
- **收尾失败不许销毁**：`NavGraph.shutdown()` 返回 False 表示框架 worker 未按时退出，此时保留句柄、失败对象（模块/图）由控制器隔离持有到进程结束（丢引用会被 GC 不定时析构）、置控制器污染态、拒绝下一轮启动。模块 `cleanup()` 与步骤会话都把这个结果向上传播。销毁仍在被原生线程使用的对象会崩在 `MaaFramework.dll`（`MAAFW_GUIDE §7.1`）。
- **`on_error` 会吞动作失败**：协议里「识别命中但动作失败」也走 `on_error`，所以基础设施故障必须走 `report_fatal()` 通道，不能靠图结构兜底；`run()` 在 job 结束后还要复查一次 fatal。
- **同一步骤里换图 / 重连**：`StepSession.graph()` 第二次调用 = 换一张图，先把上一张 `shutdown()` 收摊；收不干净就隔离持有、**锁死会话**（后续 `graph()` 一律拒绝，`close()` 也不还宿主资源）——两张图共用同一个 ctx，叠原生回调会崩，而原生 worker 还活着就销毁句柄同样会崩。`start()` 是幂等的，重启后重连必须走 `relink()`，它会先停旧采集器——旧采集器挂在随进程失效的句柄上，`_start_wgc_capture` 见到「运行中」会直接返回，不停就永远是那只死的。
- **无进展判据归属**：`run(stall_s=...)` 默认不启用，模块仍用总时限；只有启动链显式传入。心跳取「WGC 帧号变化」与「节点命中」较晚者，采样必须比窗口细（启用时 0.1s，未启用 0.5s 只做健康告警）——否则一直在动的画面会被判成静止。「画面冻住」与「采集断了」是两种语义：前者 `stalled`、后者 `report_fatal`。
- **补丁日预算为什么按三段合并**：真机补丁日实测首段从找到窗口到重启提示用了 265s，面板默认 300s 只剩 33s；补丁日还要多跑「重启 + 二次启动」，所以按三段合并给预算（数值见 `LaunchGameStep._PATCH_DAY_BUDGET_S`），平常日不变。等窗口与启动器回退共用同一绝对截止时间，每次拉起前先看停止信号与剩余预算。
- 实测基线已更新：窗口 13s 出现只是"能连"，资源更新日要 1 分 51 秒才到干净大厅；`hall_timeout_s` 默认 300 秒。
- 参数里带 `-nosound`，游戏本身不出声——「运行时静音游戏」对这个游戏基本没有作用对象（找不到音频会话）。

### 1.18 [covers.py](./covers.py) — 模块封面（声明归模块，解析归核心）

**三方分工**（模块管理弹窗的卡片底图走这条链）：

| 责任方 | 职责 |
|---|---|
| 插件模块 | 类属性 `COVER = "cover.jpg"`，相对自己的 `resources/` |
| 内置步骤 | 同上，但相对 `core/resources/`（步骤属于核心，图也跟着核心走） |
| 本模块 | 校验声明（拒绝绝对路径与 `..` 越界）、定位文件、解析成 URL |
| 前端 | 只消费下发的 URL，不认识 `plugins/<id>/resources/` 这类内部路径 |

- **为什么解析权在核心**：插件只声明「我有一张封面」，不声明磁盘位置、更不把绝对路径塞给前端。将来从 `file://` 换到资源服务器，只改这一个文件。
- **下发字段**：`get_initial_state.modules[].cover`（None = 无专属封面）+ `get_initial_state.cover_default`（通用默认封面）。
- **缺省即回落**：未声明 / 文件丢失 / 声明非法一律 `None` 并记 WARNING——封面是装饰，不阻断模块运行；前端三级回退（专属 → 默认 → 纯渐变）。
- **通用默认封面**：`core/resources/cover_default.jpg`，换图只改 `DEFAULT_COVER` 常量。
- **归属纪律**：模块的图跟着模块目录走（插件整体搬走不丢图），通用图放核心资源目录；发布装配对 `maaracing_master/` 是 `robocopy /E`，所以「图在插件目录内」等价于「随插件进包」，不依赖扩展名白名单。
- **测试**：`tests/test_module_covers.py`（含「前端不得硬编码插件路径」的静态锁）。

### 1.19 [step_machine.py](./step_machine.py) — 统一步循环的重试状态机（ADR-0014）

**职责**：一次「发动作 → 等后置条件 → 有限重发 → 耗尽/停止」这类**大阶段/步层的编排**，其**状态转移**（计数、时间窗、到期重发、显式失败、停止取消）的唯一解释者。调用方只喂 `Verdict`（后置条件此刻达成 / 未达成 / 用户停止）、收 `Command`（等待 / 重发 / 完成 / 耗尽 / 取消），不得再各自保留一份重试计数或时间状态——单一真源。归属决策见 [ADR-0014](../../docs/adr/0014-ownership-core-步级重试状态转移归core拥有.md)。

**接口现状**：`StepMachine(max_retries, window_s, clock=time.monotonic)`；`arm()` 标记一次尝试发出 / 送达（只重置时间窗、不动计数）；`observe(verdict) → Command`。`Verdict` / `Command` / `StepExhaustedError` 的成员以 [step_machine.py](./step_machine.py) 为真源，时钟可注入供测试喂假钟。

**时序语义（须逐条成立）**——**本节是这五条的唯一 home**：模块 docstring 只讲职责边界与「什么算一次尝试由调用方决定」，不复制这里；改时序先改本节，再核 `tests/test_step_machine.py` 的转移表锁。
- `count++` 只在窗口到期决定重发时发生、且每窗一次（窗内每拍 `PENDING` 不重复计、慢送达不多耗预算）；`arm()` 永不 `++`。
- 一次到期 `RETRY` 置「重发在途」：未送达期间每拍仍返回 `RETRY`（令调用方的重发资格持续，不靠每拍重新决策）；送达时 `arm()` 折叠在途、把窗口基准挪到送达点。
- 耗尽 = 到上限后**再等一个完整窗口**仍 `PENDING` 才 `FAIL`；故 `max_retries` 取「**不含首点的重发上限**」。
- `STOP → ABORT` 是**能力非强制**：外层已自管停止的调用方可不喂 STOP，机器只见 SUCCESS/PENDING——两种接法共用同一转移表。
- 「什么算一次尝试、何时 `arm`、用阻塞循环还是逐帧回调驱动」全部归调用方，这是各家差异的唯一来源。

**域无关（红线）**：不出现阶段名 / 节点名 / 玩法语义，节点名由调用方传入（`truth` 的 namespace 校验守引用方向）。纯标准库，可进 CI 轻量依赖集。

**消费者**：归档 speedrush `_run_flow` 的每个 UI 点击步（落地页确认走 `__confirm` 只识别探针，剂量在 `decision.json` 的 `step_retry` 段，接入细节见 [plugins/_archive/speedrush/CODE_WIKI.md](../plugins/_archive/speedrush/CODE_WIKI.md)）。

**测试**：`tests/test_step_machine.py`（三 verdict × 五 command 转移表逐链复刻 + 在途 hold 时序锁）。

> navkit 原包已拆：步进即本文件；策略引擎、策略装配器与阶段追踪器只服务归档鉴宝，已随插件沉到 `plugins/_archive/treasure/core/`，核心层不再提供。

### 1.20 数据看板：资格声明与内容契约

**资格位（模块自述）**：`ActivityModule.HAS_DASHBOARD` 是显式旧标志，`DASHBOARD_CONTRACT` 是新契约版本（`0` = 已登记但尚未实现，不进入候选集；大于 `0` 的版本才生效）；两者任一成立即进入候选集。资格并集由 `base.declares_dashboard()` 单点定义，`get_module_info()`、`get_initial_state.modules[]` 的 `has_dashboard` 与路由共用；内置步骤恒 `False`。

**内容契约（新模块）**：模块置 `DASHBOARD_CONTRACT = 1` 并实现 `read_dashboard()`，返回版本化 block 载荷（`stats` / `list` / `text` / `path` / `action` / `empty`）。标题、布局、间距、配色、翻页与生命周期归前端看板中心；模块只组合 block 与文本。「有看板但还没有数据」用 `empty` 块表达（标题必填、说明可选），前端以「没有候选」空态同一套视觉渲染，不拿 `text` 块拼空态。新增视觉原语时扩展共享 block 词表（[dashboard_contract.py](./dashboard_contract.py) + 前端渲染器），不做模块私有页面。

**统一路由与校验**：`get_module_dashboard(module_id)` 只按 id 分发；`normalize_dashboard()` 校验版本、block 白名单、色调与标准动作（当前 `open_user_data_folder`），非法块丢弃并记 WARNING。动作只走白名单，后端不下发 HTML、不接受任意 RPC/URL。版本 `0` 的占位模块返回「看板尚未实现」的明确错误。

**不建实例 / 不持有正文**：看板数据来自持久化或既有 RPC；core 不创建模块实例，也不持有任何模块业务字段。

**测试**：`tests/test_dashboard_contract.py`（版本 / block 白名单 / 非法块 / 动作白名单 / 兼容桥 / 路由不建实例）、`tests/test_module_dashboard_contract.py`（资格位、版本 0 占位与列表下发）、`tests/test_frontend_dashboard_center.py`（前端渲染器覆盖全部 block 类型 / 候选集与统一路由）。

### 1.21 [maa_option.py](./maa_option.py) — 框架侧落盘策略

**职责**：在启动时把 maafw 的 `framework/config/maa_option.json` 固定为「文本日志开（含框架自带 7 天回收）、失败截图关」，与界面两项调试开关解耦——那两个开关只管应用自己的调试语料与会话日志。

- 固定值：`logging=true`（写持续文本日志，所有级别；每次启动在后台删除 `framework/debug/` 下超过 7 天的 `.log`/`.jpg`/`.png`）、`save_on_error=false`（不落失败截图）。`save_draw` / `draw_quality` / `stdout_level` 不由本模块改。
- 为什么关失败截图：框架的「出错」口径是**一次节点执行到超时都没有命中**（动作失败、节点无效同样算），包括模块有意做的负向探针（驾驶中每 0.5 秒问一次横幅在不在）；这类图实测约 2.3GB/天、95% 以上是噪声。视觉证据由应用的 DEBUG 开关按需提供。
- 成本（实测 5.12.3 + 驾驶流程）：文本约 183MB/天。`maafw.log` 满 16MB 复制为 `maafw.bak.<时间>.log` 后清空当前文件，备份不按数量轮转；只靠框架 7 天回收会到 ~1.25GB，故启动时 `prune_log_backups()` 把备份总量压到 256MB，文本部分稳定在 ~272MB（备份 + 当前文件）。
- 写文件走「临时文件 + 原子替换」：半截 JSON 会让框架回落默认值。
- **生效时机**：框架只在 `Toolkit.init_option()` 那一次读配置，故启动时写一次；运行中改界面开关不重写。
- 边界：`logs/sidecar_stderr.log` 不在本模块管辖（它是崩溃诊断的最后手段），由 shell 侧按 8MB 上限轮转；`data/`（业务库与用户资产）与 `evidence/`（C 证据冻结，随日志开关）也不在此。

**测试**：`tests/test_maa_option.py`。

### 1.22 [gpu_counters.py](./gpu_counters.py) — GPU 引擎计数器（PDH）

**职责**：读 Windows 自带的 GPU 引擎性能计数器，给性能面板提供**跨厂商**的整卡占用与**按进程**的占用（`perf_sampler` 的主源，见 §1.14）。

- 零依赖：系统 `pdh.dll` 经 ctypes 直调（`PdhOpenQueryW` / `PdhAddEnglishCounterW` / `PdhCollectQueryData` / `PdhGetFormattedCounterArrayW`），不引 pywin32、不起子进程。
- 实例名 `pid_10576_luid_0x00000000_0x00011E0F_phys_0_eng_0_engtype_3D` 拆出 pid / 显卡 LUID / 引擎类型；`aggregate()` 给两条口径：整卡 = 每个引擎把所有进程求和后取最忙的那个（引擎并行，不能相加），本进程 = 该 pid 各引擎之和，均截到 100。
- 值是「距上一拍这段区间」的平均占用，所以首次 `read()` 必然无数据（返回 `None`），常驻句柄每拍读一次。
- 为什么不用现成的库：`GPUtil` / `gpuinfo` / `pynvml` 都是 `nvidia-smi` 的包装（只覆盖 NVIDIA、拿不到按进程算力），`pyadl` 停在 2017 年且只管 AMD 还要带驱动 DLL。

**测试**：`tests/test_gpu_counters.py`（只锁解析与聚合；PDH 调用依赖本机硬件，不进单测）。

### 1.23 [achievement.py](./achievement.py) — 成就机制（注册索引 / 追踪引擎 / 进度存档 / 事实门面）

**契约 home**：行为契约（六条机制与事务顺序）的正本在 [achievement.py](./achievement.py) 的模块 docstring；本节只记跨模块可见的理由与数据面口径，两者不一致时以 docstring 为准。

**定义与状态分离**：成就定义是纯数据，进度与解锁态是存档。定义有两个来源、同一条注册路径——
插件在自己的文件夹放 `achievements.json` 并在 `manifest.py` 声明可选 `ACHIEVEMENTS` 相对路径指针；
core 自带一份 `resources/achievements.json`，`mod_id` 固定为 `core`（保留命名空间，插件声明同名即被 registry 拒绝）。
两者都经 `register_catalog` 进 `ACHIEVEMENT_REGISTRY`（无运行态的声明索引），引擎由 sidecar 持有并在构造时读取。

**catalog 字段**：`id` / `title` / `description` / `category`（插件自定义分组，core 不解释）/ `tier`（`normal`｜`rare`｜`precious`，缺省 `normal`）/ `hint`（触发条件文案）/ `hidden` / `rule`。`tier` 与 `hint` 只供展示、不参与判定；**第四档视觉（隐藏）由 `hidden` 承担**，不占 `tier` 枚举。`schema_version`（定义版本）与存档的 `store_schema_version` 是两个独立字段。

**规则**：`count` / `count_if` / `sum` / `max` / `all_unlocked`，字段、初值与边界见模块 docstring。`all_unlocked` 只在本插件范围内求值，空依赖集在 catalog 校验时拒绝。`sum` 的累加结果非有限时拒绝该条本次更新（不饱和——饱和会改写真实累计值），保证内存与存档里永远不会出现 `NaN` / `Infinity`。

**提交语义**：锁内算出候选状态 → 原子落盘成功才提交 → 提交后锁外发解锁回调。落盘失败整体回滚、事实记未提交。`consumed_keys` 是有界 FIFO（`DEDUP_WINDOW`），去重保证只在保留窗口内成立。落盘用 `allow_nan=False`，非有限数漏网时写盘失败而不是写出非标准 JSON。

**存档与三种写操作**：`%APPDATA%/MaaRacingMaster/data/achievements.json`。

- **规范化**：读盘与导入共用同一套值收敛——`progress` 只收 `null` 或有限数值（保持原类型），`unlocked` 收非负有限数值并转 `int`，`consumed_keys` 只收非空字符串；未知 `global_id` 不清洗。字段**缺失**按旧档兼容（当空集合），字段**显式为 `null`** 按损坏处理——`null` 不是合法的 v1 结构，静默当空会吞掉损坏信号（导入端同样整份拒绝）。
- **运行闸**：导入/重置要求当前未运行（`_worker` 非空即拒），与 `start` 共用 sidecar 锁；导入还要在选完文件后于同一锁区间复核一次——文件对话框不占锁，选文件期间用户仍可能启动任务。
- **损坏修复**：解析失败、数值非法或版本字段读不懂时，先把原文件复制为 `<stem>.corrupt-<时间戳到微秒>`（独占创建），再写回规范档；复制失败转只读（`frozen_reason=corrupt`），原文件一个字节不动。修复后的档立即落盘，避免每次启动重复修复。
- **导出**：`export_store` 导出存档本体加 `exported_at` / `app_version` 两个元信息键（文件不存在时导空态）；损坏且无法留备份时改导出内存态（规范后的空档），不照抄必然被导入端拒绝的非法原文件。
- **导入**：`import_store` 走「校验版本与数值（非法整份拒绝）→ 备份现档 `<stem>.pre-import-<时间戳>` → 补偿解锁与元成就 → 原子写 → 同步内存」。补偿只补「进度达标但缺解锁记录」的条目，不撤销既有解锁（规则目标提高不影响历史解锁），且全程不弹通知。
- **重置**：`reset(scope)` 只接受 `all`（全清进度、解锁记录与去重键）；单项重置会牵连依赖它的元成就，级联语义定案后再开放，RPC 同样只放行 `all`。
- **冻结**：存档版本高于本程序时只读（`frozen_reason=version`）：不累计、不解锁、不写盘，import / reset 一律拒绝；`reload_from_disk()` 与启动加载走同一条路径（规范化 + 修复 + 补偿）。

**事实门面**：`report_fact(kind, dedup_key, payload)` 尽力而为、永不抛；未绑定引擎即无操作。`kind` 由定义侧声明，`dedup_key` 的唯一性由上报方保证（UI 事实用每条一个 uuid）。

**坑点**：

- core 的四条成就依赖前端上报的 UI 事实（`note_ui_event`：开始/取消倒计时），**可伪造**；成就不带实物奖励，接受该风险。
- 事实种别名不含任何可调参数（窗口、阈值留在 sidecar 常量里）：写进名字就等于把参数焊进 ID，调参就要换 ID、旧进度变孤儿。
- 隐藏成就未解锁时后端遮蔽 `title` / `description` / `hint`，同时不下发 `agg` / `target` / `progress`——只藏文案而留着进度条，等于把条件写在脸上；`tier` 固定为 `hidden` 供前端走隐藏视觉。前端不能只靠自己隐藏。
- 存档修复优先留证：宁可转只读也不覆盖唯一原件；`get_achievements` 透出 `frozen_reason` 与 `repaired_backup`，页面据此区分"版本过高"与"损坏只读"，并告知备份文件名。

***

### 1.24 [hall_return.py](./hall_return.py) — 崩溃层退路（退出类控件回溯到大厅）

**职责**：按轮尝试退出类控件（关闭叉 → 返回箭头 → 主页按钮），每点一次重新判大厅锚点，命中即返回成功。轮数与总时长双上限，防止在无法退出的页面上无限点；停止在途立即收手。

**为什么只点退出类控件**：`advance` 的白名单是「继续 / 进入 / 领取」，语义是往**前**推进——流程中段点它可能点进更深的页面。退出类控件点完是往回走。三层失败设计里，`advance` 属异常层（清掉挡住按钮的弹窗，让原流程继续），本模块属崩溃层（页面已认不出，只能往回退）。

**调用契约**：大厅判据由调用方传入节点名（大厅锚点是各模块自己的知识，core 不点名业务层）。退出类控件的识别规格不写在代码里——它们是启动链里的三个纯锚点节点 `startup.spec.close_x`（关闭叉）、`startup.spec.back`（返回箭头）、`startup.spec.home`（主页键，终局出口），本模块走 `NavGraph.node_spec()` 按名取回同一份参数（模板 / 搜索区 / 阈值 / 色彩域）再自己匹配，`SPEC_NODES` 的顺序即优先级（返回排在主页前：能退一级就不直接跳大厅）。因此**调用方的图必须装上启动链 bundle**，否则按名取不到规格、每一轮都跳过全部控件（缺装时打一条 WARNING，不静默空转；极速狂飙的装配与测试锁住这条）。当前唯一使用者是极速狂飙的失败收口，后续模块可直接复用。

***

### 1.25 [reward_popup.py](./reward_popup.py) — 奖励弹窗读取框架（几何脚手架，零业务语义）

**职责**：`find_title`（中心带找「奖励」标题 → 弹窗在位判据）+ `read_cards`（标题以下按卡底白色标签条锚定卡片 → `RewardCard(rect, count_crop)` 载荷）。**只给几何，不认物品**：卡里是什么、数量语义、值不值得记全是领域知识，留各消费者自己的层。

**为什么住 core**：游戏所有值得记录的物品都按同一个「奖励」弹窗模板发放（全游戏级 UI 模式，非某模块私有）；识别与几何解析只此一份，物品识别未来在 `RewardCard` 载荷上搭建。模板 `common_popup_reward_title.png` 与启动链规格节点 `startup.spec.reward_title` 同一份真源（全局模板目录）。

**已知边界（脚手架范围，非缺陷）**：多行分页的截断行卡片（无白色标签条）不识别；几何比例（卡顶 = 条顶 − 4.1×条高、计数带 = 条顶以上 30% 图区高）由三张金样标定，`tests/test_core_reward_popup.py` 锁行为——换皮肤导致标签条形态变化时按同口径重标。
- 引擎会保留插件移除后残留的 `global_id` 进度（**不清洗**）：插件临时不可用与真删除没法区分，清掉就等于误伤。

***

### 1.26 [bridge_contract.py](./bridge_contract.py) — 桥参数契约表（单一声明表）

**项目术语**：这里的「桥」= 我们在 MaaFramework 注册的自定义识别器（`MaaRM_Template` / `MaaRM_Ocr` / `MaaRM_ColorMatch` / `MaaRM_Advance`）与自定义动作（`MaaRM_Click` / `MaaRM_Input` / `MaaRM_Probe`）；「契约表」= 每个桥的参数键集合、类型、必填与文案的**唯一**声明处。

**为什么要有一张表**：`custom_recognition_param` / `custom_action_param` 对框架是不透明 blob——官方 schema 把这两个字段定义成 `jsonDefaultObject`（任意 JSON、无类型约束），框架原样透传、不解析内部键，官方也不提供 custom 片段生成器（只有空槽文件与一份手写示例）。所以「参数里能写哪些键」只能由注册方自负；它一旦与实现漂移，表现就是**校验全绿、真机静默失效**（键被吞掉、日志不报错、屏幕上什么都不发生，issue #99 与 `mode` 幽灵键都是这一类）。

**派生关系（改一处，其余自动跟着变）**：

- `tools/pipeline/gen_schema.py` → 两份编辑器用 `schema/custom.*.schema.json`（`--check` 只校验，不入库手改）；
- `tools/pipeline/truth.py` 的三张白名单（`RECOGNIZER_PARAM_KEYS` / `ACTION_PARAM_KEYS` / `NESTED_PARAM_KEYS`）——真源节点多写键在 CI 变红；
- `tests/test_bridge_contract.py` → G1 用 AST 扫 7 个桥类体实际读取的字面量键，与声明表**双向**比对（多读=漏登记、多写=幽灵键，两边都红）；G2 校验入库 schema 就是渲染结果；另有墓碑断言（`mode` / `target` / `guarded_by` 重新出现即红）。

**为什么住 core 而不是 tools**：运行期可读、生产进程不依赖仓库工具目录；本模块**零依赖**（只 `typing`，不 import `maa`/`numpy`/`cv2`、顶层不做 IO），所以 CI 与校验器都能按路径直接加载。注意它只管**契约**，不参与运行期的参数解析或校验——桥类仍各自读参数，本模块不改变任何识别/动作行为。

**改桥参数的流程**：改实现 → 改本表的键（类型/默认/必填/文案）→ 跑 `gen_schema.py` 重生成 → 跑 `truth.py` 与 `tests/test_bridge_contract.py`。

**未做（有意留白）**：运行期参数诊断（对未知键在运行时告警）不在本次范围——它是行为变化，需单独评估噪声契约（整会话去重、DEBUG 级、`MAARM_APP_PARAM_GUARD` 提升级别），不要顺手往桥里加。

**已退役片段的处置（别照抄）**：归档鉴宝宿主 `_archive/treasure/core/nav_kit_v4.py` 的 `MaaRM_Policy` 桥**从未进现役注册表**（现役 7 个桥见上），它的 schema 段已随宿主退场一起删掉——登记表只描述现役宿主真能执行的东西，留着等于把病种放回来。退役用例 `test_navkit_truth.py::test_schema_files_present_and_policy_absent` 由「断言存在」改为「断言不存在」，谁加回来谁先红。归档真源里另有 5 处 `arbitration.margin` / `round_from_template`（退役检测器私有），**未动**，作为独立验收项另做。

## 2. 模块依赖与持有关系

### 2.1 导入关系图

```
core/sidecar.py（JSONL RPC handler）
  ├── core.opencv_utf8_patch（中文路径补丁，须先于任何 cv2 存图生效）
  ├── core.controller.MaaRacingMasterController
  ├── core.builtin_steps（启动/关闭游戏内置步骤，§1.17）
  ├── core.base（声明工具：declares_dashboard / overrides_classmethod）
  ├── core.config_ui_contract（模块配置表单契约）
  ├── core.maa_option（框架侧落盘策略，§1.21）
  ├── core.paths（用户数据目录结构）
  ├── core.process_priority（进程优先级提升/回退）
  ├── core.perf_sampler（性能采样器，§1.14）
  ├── core.logger.logger
  ├── core.window_utils（DPI awareness / 物理手柄探测）
  ├── core.remote_meta（远程元数据校验与外链目标表，§1.12）
  ├── core.perf_contract（性能面板声明校验与取值规范化，§1.15）
  ├── core.covers（封面声明 → URL 解析，§1.18）
  ├── core.registry（插件自动扫描注册）
  ├── core.achievement（成就声明索引/引擎/进度存档/事实门面，§1.23）
  └── core.dashboard_contract（看板 block 校验与兼容桥，§1.20）

MaaRacingMaster.Shell（C#，不导入 Python）
  └── PythonSidecar（stdin/stdout JSONL 通信）
        └── 子进程：python -m maaracing_master（core/sidecar.py）

core/controller.py
  ├── core.sidecar（handler） / core.registry
  ├── core.base.ActivityContext / core.base.ActivityModule
  ├── core.clicker（点击方式）/ core.gamepad_cursor / core.audio_volume
  ├── core.window_utils.find_game_hwnd / resize_game_window_720p / is_window_on_screen
  ├── core.logger.logger
  └── plugins.<id>.module（ActivityModule 启动分发）

core/registry.py（插件真源入口：manifest = ID + MODULE_CLASS + 可选有效期）
  ├── core.base.ActivityContext / core.base.ActivityModule（注册类型与实例化）
  ├── core.module_validity（有效期解析与判定，纯函数）
  └── core.logger.logger

**身份口径**：`manifest.ID` 是插件的持久身份——注册键、节点前缀、配置槽与用户数据目录都取它；目录只负责定位文件，外置后可以改名而不动 ID。类属性 `ID` 只是可读值，宿主运行身份统一取注册键（`Controller.current_module_id`），类 ID 缺失或与 manifest 不一致只记诊断、不拒绝注册；与内置步骤同 ID 的插件在注册期直接拒绝。

core/yolo_detector.py
  └── core.logger.logger

core/ocr.py（§1.11，插件间共享的识别引擎）
  ├── core.image_io.to_bgr（通道序唯一边界）
  ├── core.logger.logger
  └── rapidocr（函数内延迟导入，不在模块导入期拉重依赖）

core/debug.py
  └── （纯 OpenCV/numpy，单 IO 线程生产-消费者）

core/window_utils.py
  ├── maa.toolkit.Toolkit
  └── core.logger.logger

core/remote_meta.py（§1.12，只依赖标准库：被 sidecar 引用，但不经它拉任何重依赖）
  └── （无 core 内部依赖）
```

### 2.2 运行时对象持有关系

```
core/sidecar.py（MaaRacingMaster.Shell 托管）
  └── controller: MaaRacingMasterController
        ├── debug: NavigationDebugger
        ├── controller: Win32Controller（仅连接校验用途，不作取帧来源）
        ├── ctx: ActivityContext（能力门面；持 WGC 采集器、手柄租约等托管资源）
        └── 活动模块实例（start_module 经 registry.create_module 按需创建）
              └── tasker: Tasker（bind 了 WgcapController）
                    ├── context_sink: PipelineLogger
                    └── resource: Resource
```

> MAA 对象（`Tasker` / `Resource`）由**活动模块实例**创建并持有，主控不再持有；模块经 `ActivityContext` 窄接口访问 capture / gamepad / debug\_renderer 等能力。拓扑约束（帧从中心缓存来、动作从队列走）见 [ADR-0003](../../docs/adr/0003-arch-core-运行时拓扑硬约束.md)。

***

## 3. 关键类与函数索引

### 3.1 controller.MaaRacingMasterController

| 方法                                             | 说明                                                                     |
| ---------------------------------------------- | ---------------------------------------------------------------------- |
| `__init__()`                                   | 初始化能力门面、点击方式、急停等（截图通道唯一，无后端选择项）                                        |
| `connect()`                                    | 幂等窗口连接：短路前先校验句柄仍有效（手动关游戏后旧句柄失效则重连）；仅创建 `Win32Controller(hWnd=...)`，连接超时 10s 保护 + 720p 窗口统一 + 屏幕内校验；前台(鼠标)模式在**首次建连**时切游戏前台 |
| `clear_run_requests()`                         | 受理新一轮时清手动停止/停止信号/退出请求（侧车 `start` 锁内、worker 创建前调用）；worker 启动后不得再清 |
| `begin_run()` / `end_run()`                    | 运行边界：获取/释放全局性质（静音按轮获取/恢复）；前台(鼠标)模式**每轮开始**把游戏切到前台——按下「开始」是用户明确意图，`connect()` 幂等短路时由这里兑现；`bg_winpos` 每轮把游戏窗口压到 Z 序底部（移窗口点击的前提）；`bg_cursor` 不动窗口；侧车按队列轮次调用 |
| `start_module(module_id, start_from)`          | 分发到插件模块并启动（断点 `start_from` 由模块自己解析）；`start()` 返回 True 才记自然完成；启动段与执行段同一清理边界；收尾失败撤销自然完成、隔离模块并置污染态 |
| `stop()`                                       | 停止模块、中断 Pipeline、销毁手柄                                                  |
| `set_click_mode(mode)` / `intent_mode`         | 点击方式切换：前台鼠标 / 后台(游戏动 / 鼠标动) / 仅意图开关                                               |
| `run_builtin_step(step_id, config)`            | 跑一个内置步骤；按 `required_resources(config)` 建会话（窗口连接 / 截图 / 手柄），`finally` 统一回收                         |
| `execution_active` / `last_step_outcome`       | 「有执行体在跑」（模块或步骤，sleep 与急停的唯一判据）/ 上次步骤的业务结果                                      |
| `release_step_session(grp)`                    | 回收步骤会话的宿主资源：Context → 按 owner 销毁手柄 → 停采集（窗口连接不在此列）                                  |
| `adopt_window(hwnd)` / `forget_window()` / `locate_game_hwnd()` | 采纳已定位的游戏窗口 / 关闭后清掉失效句柄 / 定位窗口的唯一顺序（接管句柄 → 进程名 → 标题）              |
| `request_exit()` / `exit_requested`            | 步骤请求「本轮结束后退出本程序」，sidecar 据此发退出事件                                       |
| `set_mute_game(enabled)`                       | 运行时静音游戏；运行中切换立即生效（关=恢复原值，开=重新静音）                                                  |
| `set_emergency_stop(enabled)`                  | 急停开关（后台轮询回路；只在程序接管操作期检测按键）                                                   |
| `gamepad_available()`                          | vgamepad / ViGEmBus 驱动可用性探测（缓存）                                        |
| `_get_gpad()`                                  | 懒创建并返回虚拟手柄（复用，不销毁重建）                                                   |
| `_reset_gpad()`                                | 摇杆归零+按钮释放（不销毁）                                                         |
| `_destroy_gpad()`                              | 销毁虚拟手柄：显式 ctypes `vigem_target_remove` 从总线拔除（确定性）                      |
| `_start_wgc_capture()` / `_stop_wgc_capture()` | 启动/停止 WGC 中心采集器（幂等）；失败即"截图链路不可用"，无 MAA 回退                              |

### 3.2 yolo_detector.YOLODetector

| 方法                                                 | 说明                                                       |
| -------------------------------------------------- | -------------------------------------------------------- |
| `__init__(model_path, conf, iou)`                  | 初始化ONNX会话（DirectML/CUDA/CPU降级）                           |
| `__call__(img_rgb, roi)`                           | 推理入口：返回 `(by_class, detections, all_raw_dets)`——`by_class` 每个已声明类别都有键，`all_raw_dets` 为低阈值全量检测（debug 可视化用） |
| `_nms_per_class(xyxy, scores, classes, mask, ...)` | 按类别分别做NMS，返回原始下标                                         |
| `_to_dets(...)`                                    | 索引转 `(by_class, dets)`                                     |

### 3.3 debug.NavigationDebugger

| 方法                                 | 说明                     |
| ---------------------------------- | ---------------------- |
| `begin_run(run_id)` / `end_run()`  | 开/关一次运行的时间线（侧车按队列轮次调用） |
| `open_scope(owner, label, save=...)` / `close_segment(scope)` | 控制器按运行项开外层作用域（`save` 取模块的 `DEBUG_SAVE` 声明）；关作用域前先排空 |
| `open_segment(owner, label, ...)` / `DebugSegment.close()` | 执行器压/弹段（跳转图自动；模块控制段在 P2） |
| `set_frame_source(fn)`             | 登记中心缓存取帧口，返回 `(rgb, fid, ts_ns, age_ms)` |
| `get_peep_frame(after_seq)`        | 预览帧 + 元数据；序号未变返回 `state=same`，不重编码 |
| `status()`                         | 运行编号、当前段/阶段、序号、降级标志与分项计数 |
| `enabled` / `peep_enabled`         | 运行级开关；切换作为有序事件入队 |
| `update_peep(peep_img)`            | 旧入口：PEEP 兼容缓冲，仅归档模块在用，不参与新协议 |

### 3.4 基础工具方法速查（core 共享）

跨模块高频工具函数，本表统一索引：

| 方法                              | 所属模块                             | 说明                                                     | 关键参数/坑点                                                 |
| ------------------------------- | -------------------------------- | ------------------------------------------------------ | ------------------------------------------------------- |
| `ctx.capture.screenshot()`      | capabilities.py `CaptureAdapter` | 截图 RGB ndarray（**只读 WGC 中心缓存**，无帧返回 None）              | 唯一取帧入口；不得回退同步截图，返回 None 按"采集链路故障"处理，不得当作"画面无变化"         |
| `ctx.lifecycle.sleep(seconds)`  | capabilities.py `LifecycleAdapter` | 可中断睡眠：≤0.1s 分片检查停止信号，**墙钟时长 ≥ 入参**（deadline 分片+余数补齐）    | 不能用 `int(s/0.1)` 量化迭代：小于 0.1s 的入参会被静默退化为零睡眠忙旋，饿死同进程其它线程；语义由 `tests/test_capabilities_lifecycle_sleep.py` 机检 |
| `NavigationDebugger(debug_root)` | debug.py                         | PEEP 实时预览 / debug 截图标注，支持 template\_rects + detections | §3.3；调试模式说明见 §5                     |
| `has_physical_controller()`     | window\_utils.py                 | XInput API 遍历 4 端口，任一连接返回 True                         | DLL 回退 xinput1\_4 → xinput9\_1\_0 → xinput1\_3；§4.3 坑点 |

***

## 4. 类速查表

| 类名                                   | 文件                                                                                        | 核心职责                                 |
| ------------------------------------ | ----------------------------------------------------------------------------------------- | ------------------------------------ |
| `MaaRacingMasterController`          | core/controller.py                                                                        | 主控编排：能力门面 + 模块生命周期 + 全局设置            |
| `ActivityModule` / `ActivityContext` | core/base.py                                                                              | 模块基类 / 能力门面（窄接口 + ExitStack 生命周期）    |
| `Registry`                           | core/registry.py                                                                          | 插件自动扫描注册（扫 `plugins/*/manifest.py`；含有效期门与自动选中过滤）  |
| `Sidecar`                            | core/sidecar.py                                                                           | JSONL RPC 业务后端（Shell 托管）        |
| `NavigationDebugger`                 | core/debug.py                                                                             | 运行级调试流（帧+控制事件 FIFO、单 IO 线程、PEEP 与索引）与旧视图     |
| `Logger`                             | core/logger.py                                                                            | 内存+文件双写日志；会话目录 `logs/<ts>/`（日志 + 伴随产物同放）    |
| `RapidOcrEngine` / `OcrText`         | core/ocr.py                                                                               | 单 ROI 文字识别（懒加载 + 失败降级）；逐块/合并两种文本取法（§1.11） |
| `OcrBlock` / `AdvanceRecognizer`     | core/ocr.py、core/advance.py                                                               | 整帧文本块（文本 + 归一化框）；未知页面按文案找推进按钮，含三条误点防护（§1.11） |
| `AchievementEngine`                  | core/achievement.py                                                                       | 成就追踪：事实 → 规则累计 → 原子落盘提交 → 锁外发解锁回调；导入/导出/重置与冻结态（§1.23） |

> 活动域类（`SpeedRushModule` 等）见对应 `plugins/<id>/CODE_WIKI.md`；GUI 壳类见 [apps/MaaRacingMaster.Shell/README.md](../../apps/MaaRacingMaster.Shell/README.md)。

***

## 5. 坑点与调试

### 5.1 系统层

| 坑点                        | 说明                                            | 解决方案                                           |
| ------------------------- | --------------------------------------------- | ---------------------------------------------- |
| 截图需要管理员权限                 | PrintWindow/BitBlt需要提升权限                      | Shell exe manifest 自动 UAC 提权（一次，child 继承） |
| cv2不支持中文路径                | imread/imwrite在中文路径下失败                        | opencv\_utf8\_patch.py monkey-patch            |
| YOLO ONNX 导出              | `onnx.export(simplify=True)` 可能产生损坏模型（推理结果错乱） | 导出时关闭 simplify，或导出后校验精度                        |
| ORT-DML 并发崩溃           | 两个 GPU run 同时在飞即崩（onnxruntime #20713），与锁占时长/CPU 并发无关 | 全部 GPU run 走 `dml_lock` 串行持锁                    |
| GPU 消费者排班             | 多个消费者（感知/线观测）共锁时靠抢锁，碰撞与长尾不可控            | `dml_lock.SLOTS` 槽位交接：前一个消费者放锁后 `mark_done(seq)`，后一个 `wait_done(seq, timeout)` 再开工；纯时序原语，不含业务语义 |
| ORT-DML 派发税与 capture   | run 是分辨率无关的阻塞调用（MoGe 时代实测 ~40ms 固定税，降分辨率无效）；`enable_graph_capture` 首次 run 即崩 | 降税只有减节点（更小骨干）一条路；capture 路线不可用（证据 commit `bc76ac9`，实验体随 #20 退役） |
| 标注写进像素会毁掉模板 | 落盘帧同时被 PEEP、回放、模板标定三处消费；一旦在上面画字幕/框，裁出来的模板天生带污染。赛季更新后的公告页就是活例：左上角返回按钮被状态行压住，同一张模板从带字帧裁出来分数掉一截，好图被判成废图 | 证据帧与视图帧分离：落盘只写原始像素，标注入 `frames.jsonl` 的 `overlay`（归一化坐标），消费方自己画。禁止在 `_process` 的 save 分支加任何 `cv2.putText`/`rectangle` |

### 5.2 光标导航

**接入状态**：识别与控制语义都在 `core/gamepad_cursor.py` 引擎里，但引擎当前**未接入任何点击方式**——手柄点击方式已从 `core/clicker.py` 下线（分派、任务槽、绑定与自愈层一并移除），也没有主循环消费者；导航点击由 real / bg_winpos / bg_cursor 承担。下表是**复用该引擎时必须成立的坑点**，不是「现役行为」清单；避让判定（`auto_shoo`）与「遮挡证据取位」两层已随之移除，恢复时按最后几行的教训重新接，别直接抄配置。

| 坑点                     | 说明                                                  |
| ---------------------- | --------------------------------------------------- |
| 识别口径                   | 签名剖面法：`STATE_SIGNATURES` 定义 normal（白盘）/ interactive（灰心白环）两态的色值、半径与环厚；`CORE_AREA` / `RING_AREA` + 圆度阈值先筛候选，`THRESH_SCORE` 为归一化匹配分下限 |
| 时间连续性先验                | 上帧位置在 `JUMP_DIST` 内才启用先验；连续丢失达 `MISS_STREAK_RESET` 后放弃先验、直接接受最高分——否则错误目标会把光标锁死                     |
| 摇杆死区与增益                | 唯一真源是 `resources/stick_speed_model.json`（`deadzone` / `k` / `resolution`），文档与代码不得另抄数值                                |
| 趋近控制                   | `v_des = KP·dist`；按视觉延迟 `LAG_S` 与停靠余量 `STOP_MARGIN` 提前收油；单步位移不超过剩余距离                                  |
| 销毁手柄复位光标               | `del gpad` 游戏自动把光标复位到左上角，比摇杆归中可靠                    |
| 微调幅度不得低于死区             | 摇杆量低于模型死区不产生位移；微调基础幅度取 `MICRO_MAG`（与模型死区一致），不要再加「小于 N 就归零」的阈值                          |
| 微调挡位                   | `MICRO_GEAR_TABLE` 按剩余距离分挡：远挡大步减少逼近次数，近挡小步防过冲                                    |
| 丢失上限                   | P 趋近与微调各有连续丢失上限（`MAX_P_MISS` / `MAX_MICRO_MISS`），超限快速失败、交外层下帧重试                                  |
| 模板匹配正反逻辑               | True=匹配到算成功；False=模板消失算成功                           |
| 避让候选必须超出「到位容差」        | 避让候选若离当前位置 ≤ 60px 必须跳过：导航在容差内判「已到位」零移动——被屏幕边界 clamp 的避让点最易刚好贴出遮挡圈（2026-09-14 R5 实机：避让点距光标 50px，32s 空提 95 次光标纹丝不动，label OCR 永远被挡 → S1 死等）。同意图连提 8 次未移开应升级 WARNING。（避让判定已随点击方式移除，复用引擎时按本条重接） |
| 避让闸口不得自锁                | 任何以运行期计数为条件的避让闸，其计数清零路径若依赖避让自己提交的动作，永久 skip 即成死局：miss\_streak 只在导航任务 read\_pos 成功时清零，而等待态（OCR 读不到 → 无点击意图）避让是唯一导航提交者（2026-09-14 实机第二型停摆：避让任务 lost 收尾 miss\_streak≥3 → 40s 零避让，读侧拿陈旧 last\_pos 永远判「压住」）。当时用 1s 节流放行探测解决；恢复避让时同一死局会重现 |
| 丢失判据的读序（自举死锁） | `_phase_p` / `_phase_micro` 都是**先读位置、读到才推摇杆**：读到之前**不发任何手柄输入**（只有丢失收尾的 `stick_zero()` 零幅报告）。若游戏要收到手柄输入才绘制光标 / 切到手柄 UI，模块**无法自举**，且此后每次重试都是**纯重复**（无新输入、无状态改变）——加次数、加看门狗都救不了，该动的是边界的输入来源。真机 2026-09-17 两处标本：会话 `20260917_113520` 的 run #1 三个任务全丢（帧 24/46 与一个在途），手动停止重启后首次点击即成功；`20260916_215905` 的 `bid_confirm_red_btn` 连续十次丢失约二十秒，最终由用户手动确认收尾 |
| 「光标丢失」排查顺序 | 判据唯一入口是导航线程 `read_pos` 的连续读位失败（上限见文件顶部 `MAX_P_MISS`）→ 结果带 `device_lost=True`。排查先排除三条：① 取帧失败（看同一 WGC 缓存是否仍在供给识别器）；② 设备死亡（看设备创建 / 销毁是否与丢失窗口重合）；③ 连续性先验误拒——**可由代码排除**：`select_cursor` 在 `last_pos is None` 或连续失踪达 `MISS_STREAK_RESET` 时**直接接受** top（门槛 `THRESH_SCORE`），而 `miss_streak` 只在 `__init__` 与成功读位时清零、**跨尝试累加**，故「多次尝试全丢」必然发生在先验已旁路之后。余下两支（游戏侧没画 vs 画了但分数低于门槛）的取证口径见 §5.5 |

### 5.3 物理手柄 XInput

- `XInputGetState(i, buf) == 0` 表示第i号物理手柄已连接

- 尝试加载顺序：xinput1\_4.dll → xinput1\_3.dll → xinput9\_1\_0.dll

- 会**接管输入**的运行要求断开所有物理手柄，否则虚拟手柄被游戏忽略或冲突。**是否要求由
  模块的启动约束声明**（`ActivityModule.requires_exclusive_gamepad(config)`）；模块可因
  运行模式而放宽——如"只采集不控车"的录制模式反而需要物理手柄在位

### 5.3.1 人工接管期与键盘读取

- `ActivityModule.manual_input_active()`（默认 `False`）：模块声明"当前是玩家自己操作、程序不接管输入"。紧急停止（≥2 键即停）只对程序操作期生效——人工驾驶/录制阶段按键是正常操作（键盘驾驶 W+A 就是两键），急停循环据此跳过按键检测。实现见 `controller._emergency_stop_loop` / `_manual_input_active`。
- `core/key_state.py`：具名键盘按键状态读取（只读 `GetAsyncKeyState`），插件经此读取驾驶键；插件不得直接 import `window_utils`（平台件边界同 §5.3 的 `xinput.py`）。
- `ActivityModule.config_choices()`（默认 `{}`）：模块为下拉型配置项提供静态可选值；`sidecar._module_config_view` 并入 `_choices` 供 GUI 展示，不创建模块实例，取值合法性仍由模块自行校验。
- `ActivityModule.normalize_config()`（默认原样返回）：模块把旧版配置键折算成当前配置面，并施加自身的不变量（如直行档不许残留录制开关）；sidecar 在读回存档与接收 GUI 写入前各调一次。配置面演进留在模块内，core 不认任何模块的旧字段；归一失败记 WARNING 并按原样继续。
- `ActivityModule.CONFIG_UI_CONTRACT` / `CONFIG_UI`（默认未声明 = 无面板）：模块用有序分组声明配置面板（控件类型、标签、说明、静态选项、动态候选引用、数字约束、单条件显隐、按值换文案；分段选项可带徽章，字段可挂内联提示与宿主固定动作 `download_release` / `open_user_data_folder`）；字段键必须在本模块 `DEFAULT_MODULE_CONFIG` 内。契约与状态机见 `core/config_ui_contract.py`（`none/ok/partial/invalid/unsupported_version`），宿主只做重建式白名单与通用渲染，见 ADR-0016。侧通道：`config_summary(config)` 产任务卡摘要（入参是宿主投影后的有效配置），`config_status()` 产面板状态行（仅运行中实例，`{text, level}`）。
- 配置响应附加元数据（`_ui/_ui_state/_ui_note/_choices/_summary/_status/_rev`）由 `sidecar._attach_config_meta` 在静态视图与 live 两路统一注入；`_rev` 每次 `set_module_config` 成功 +1，前端据此丢弃过期的轮询响应。

### 5.4 MAA Framework API

API 签名、参数名与高频误用清单的权威版见 [MAAFW\_GUIDE §9「高频红线/坑」](../../docs/MAAFW_GUIDE.md#9-高频红线坑背下来)（完整签名见其 §3.3 与 §6）。本文不复述。

***

### 5.5 日志判据与取证口径

- **产出判据是「稳态重复 vs 状态变化」，不是按级别砍**：级别分布（GUI 默认 INFO 及以上）与「该不该产出」是正交的两件事；降噪改动必须同时验证「原本正常场景仍记」。三件套判据的出处见 §1.5 的产出侧约定，契约锁 `tests/test_log_noise_contract.py`（含反向用例）。

- **比较日志量用「行/帧」，不用总行数**：两场时长不同，总行数比值随时长漂移。真机实测（改前 `20260917_113520` → 改后 `20260917_141507`）总产出降至约五分之一，而 INFO / WARNING 的**每帧**产出基本不变——这才是「砍掉的是重复、不是信号」的判据。

- **`trace.jsonl` 计数必须解析 JSON，不能 grep**：布尔/枚举字段每条记录都带（`device_lost`、`ok` 等），grep 数的是「字段出现次数」而非「为真的次数」（真机 2026-09-17：grep 得 159，解析后实际 2 次）。

- **「光标丢失」的证据面**：丢失按失败链首次必记留痕（带 `原因=光标丢失`），记录里带 `p_frames`（该次点击成功读位的帧数，恒零即从头到尾没读到）。但**判据过程数据尚未落盘**：`last_cands` / `last_cand_sel`（按分数降序的 top-8，含坐标 / 分数 / 状态）每次读位都算好，却只进 `cursor_candidates()` 供 PEEP 叠加层。要定论 §5.2 留下的两支（游戏侧没画 vs 画了但分数低于门槛），需在失败链首次丢失时落一行「种子数 + top3 候选（分数 / 状态 / 中心色 / 半径）+ 取帧失败计数 + `last_pos` / `miss_streak` + 绑定后是否发过手柄输入」，并配一帧存图（证据帧为 raw 落盘，标注在 Studio 开标注层看，见 ADR-0026）。

***

## 6. 调试操作

1. **DEBUG 截图与记录**：GUI 勾选"DEBUG 截图与记录"（控制页常驻预览卡或模块设置页均可）。原始证据帧写入 `%APPDATA%/MaaRacingMaster/debug/<会话>/<模块>/<行为>/`，会话根 `index.jsonl` 记录段边界、阶段与开关；行为目录内 `manifest.json` 声明帧索引，`frames.jsonl` 记帧行（标注数据在同一行的 `overlay` 字段，Studio 回放时叠加，不写进像素）。会话编号在进程启动时生成，与日志开关无关；轮次（`_r<N>`）只作为索引字段，不进路径。
2. **PEEP 实时预览**：GUI 勾选"PEEP 实时预览"，显示最小集画面（游戏画面 + 指针 + 意图 + 段/阶段/帧龄，约 10fps；归属与阶段直接画在帧内信息条上）。数据页预览卡与悬浮窗共用同一份消费实现，同一时刻只有一个消费者拉帧；后端只在新帧时编码，前端按序号去重。
3. **入口复用现有页面**：只跑内置步骤时，数据页预览卡与设置页的 DEBUG / PEEP 开关仍然可用（内置步骤本身就是一个面板项），不新增重复的预览卡或开关。
4. **断点调试**：GUI 断点列表双击选择起始阶段，跳过前面的导航步骤
5. **MPE Studio**：`tools/pipeline/studio.cmd` 起工作台（MPE 画布编辑节点 JSON + Studio 回放 / ROI 两页），见 [tools/pipeline/README.md](../../tools/pipeline/README.md)

**用户数据目录**（`%APPDATA%/MaaRacingMaster/`，路径真源 [paths.py](./paths.py)）：

- `config/`：`profile.json`（用户偏好）、`maa_option.json`
- `data/`：运行时数据与用户资产（各活动的业务库、`data/infinite_drive/macros/` 用户录制的宏、模型权重等）。插件自有资产统一使用 `data/<module_id>/`；`paths.module_data_dir()` 按 manifest.ID 授予目录并拒绝越界子路径。插件的资产安装入口由 manifest 的 `ASSET_INSTALLER` 声明（配合 `ASSET_INSTALLER_LABEL` / `ASSET_INSTALLER_MISSING_HINT` 文案），core 只按声明加载与转发，不硬编码模块实现；安装与游戏 worker、升级冻结在同层双向准入互斥（`sidecar.install_asset_*`、`start`、`prepare_update`）
- `logs/`：会话记录 `logs/<会话>/`——运行日志 `MaaRM_<会话>.log`（含 DEBUG 级全量）、`perf.jsonl` 与 `trace/<模块>.jsonl`（共用「日志记录」开关）
- `framework/`：MAA 框架自产物（`debug/maafw.log`、`debug/on_error/` 失败截图）——落盘策略由 [maa_option.py](./maa_option.py) 固定为「文本日志开（含 7 天回收、备份上限 256MB）、失败截图关」，与界面开关解耦
- `debug/`：会话优先的取证布局 `debug/<会话>/<模块>/<行为>/`（行为目录内 `manifest.json` + `frames.jsonl`；会话根 `index.jsonl` 只记段/阶段/开关）。会话编号进程启动即存在，日志与调试两个开关只决定有没有文件
- `webview2/`：壳的 WebView2 浏览器数据（常规资料分区、`GrShaderCache` / `ShaderCache` 着色器缓存、Crashpad 转储、`.render-warmup.json` 首次预热标记），只由壳创建与维护，sidecar 只读取占用统计。分区选择、缓存上限、转储保留与首次预热见 [壳 README](../../apps/MaaRacingMaster.Shell/README.md)「WebView2 渲染与编译缓存」

**会话编号契约**（[session_layout.py](./session_layout.py) 单点）：格式 `%Y%m%d_%H%M%S`，同秒撞名一律**换名**追加 `_2`、`_3`（不复用、不叠后缀），人类可读标签到秒并把撞名序号显式写出。任何按时刻命名的落盘目录（`logs/`、`debug/`、宏组、局产物）都取用它的 `fresh_session_dir()` / `session_token_label()`，不各自再写一套防撞规则——换名这件事发生在调用方，日志级别与归属也由调用方定。

GUI 只显示 INFO 及以上；界面反馈只承载阶段进度与会让本次运行达不到预期的异常（成功回执不占通道、无组散行容器默认收起），判据见 [ADR-0022](../../docs/adr/0022-arch-shell-界面反馈只承载阶段进度与影响结果的异常.md)。记录数据（历史 CSV）同随用户数据目录管理。

**独立调试 sidecar**（不经 GUI）：`.venv\Scripts\python.exe -u -m maaracing_master.core.sidecar`（等待 stdin JSONL RPC）。
