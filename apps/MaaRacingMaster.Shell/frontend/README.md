# Shell 前端（WebView2）

> **本文是什么**：Shell 前端的开发与图标规范——文件构成、图标唯一真源、`file://` 约束、无 CDN 硬约束、配置面板与日志渲染契约。
> **本文不是什么**：不是壳工程、宿主选型、窗口形态与 IPC 契约（见 [../README.md](../README.md)）。
> **真源路由**：图标数据真源 = [`icons.js`](./icons.js)。
> **继承**：通用协作规则见 [`AGENTS.md`](../../../AGENTS.md)。

MaaRM GUI 的界面层：`index.html`（静态骨架）+ `app.js`（启动装配：标签页、窗口控制）+
`js/`（通信层与各功能模块；看板中心在 `js/dashboard.js`，关于页更新与公告在
`js/about-update.js`）+ `style.css`（样式）+ `icons.js`（图标真源）+
`vendor.morphicons.js`（图标变形动画库）。
Shell 经 `file://` 绝对路径直接加载（见 `MainWindow.xaml.cs`），无构建链、无 npm 安装步骤、
**禁止引入任何 CDN 运行时依赖**（离线可用是硬约束）。

## 页面版式（统一版心与双列骨架）

主控 / 数据 / 设置是同一套横向骨架：**左列自适应 + 右栏固定 420px**，内容版心为根元素上的
`--maarm-page-max`（1440px）并居中；窄窗口下版心退化为 12px 页边，行为与改版前一致。
落地方式：数据/设置页模板包一层 `.page-inner`，主控页用 `.control-cols`，成就页用
`.maarm-ach-inner`（右栏固定 340），三处引用同一个版心变量，不再另写宽度数字。

关于页是单列长文，保持自己的 720px 阅读宽度，不并入 1440 版心——单列内容拉到 1440
只会让长文本难读。

## 界面整体缩放（窗口小于设计客户区时）

窗口小于设计客户区（986×694）时**不重排**，整页等比缩小：壳层算好系数经 `ui-scale`
消息推过来，页面写到根元素 `zoom`，并记到 `window.__maarmUiScale`。

- **页面不从视口自己算系数**：用户把窗口拖大时系数不变，元素不会跟着放大。
- **不做宽度断点**：`style.css` 里不允许出现 `@media (max-width…)` 一类的重排分支。
- **「量矩形再摆元素」的地方都要换算**：`getBoundingClientRect()` 返回的是缩放后坐标，而布局
  视口是 `innerWidth / 系数`（实测 0.5 倍下布局宽变成两倍）。首次引导（`js/onboarding.js`）里
  统一走 `layoutRect()` / `layoutViewport()`：遮罩挡板、过渡页状态球（按占位块贴）、结束语气泡
  都算在内；更新设置弹窗（`js/about-update.js`）同样先除回系数再定位。只换算矩形不换算视口，
  遮罩会盖不全；两样都不换算，小屏上状态球会偏到左下并一起缩小。
- **`vh` 要除回系数**：`100vh` 解析的是缩放前的视口，0.56 倍下只有布局视口的一半左右。
  拿 `vh` 当「占可见高度几成」的地方（日志栏高度、弹窗与许可列表的限高、声明门正文）
  一律写成 `calc(N vh / var(--maarm-ui-scale, 1))`；系数由 `applyUiScale()` 写到根元素。
- **非法倍率一律忽略**：0 / 负数 / NaN 不是有效系数（最小化时壳层量到的是 0×0），页面保持
  当前缩放。把它当成 1 会让小窗还原后按满倍率绘制、控件被裁掉。
- **已打开的浮层要响应倍率变化**：遮罩（首次引导）与更新设置弹层都监听 `maarm:ui-scale`
  重算位置——倍率变化不一定伴随 `resize`，只靠 resize 会在换屏后偏离目标。
- **标题栏高度随缩放上报**：`drag-exclude` 里带 `titleBarHeight`，壳层据此注册原生拖动带，
  不能再用固定 52 DIP。
- 代价：字号同比缩小，0.7 倍时正文 13px ≈ 9px。承诺线为 720p @125%。

## 远程数据渲染口径（硬约束）

关于页的公告卡与「版本与更新」卡渲染的是**远程元数据**（公告 JSON、release 标记，规范见
[`docs/announcement.md`](../../../docs/announcement.md)、实现见 `js/about-update.js`），一律按不可信输入对待：

- **动态文本只走 `textContent` / DOM API**（用 `mkEl()` 建元素再填文本），不得拼字符串进
  `innerHTML`。远程渲染路径上唯一允许 `innerHTML` 的位置是 `appendIcon()`——它只喂本仓库
  静态 SVG 串。回归锁：[`tests/test_frontend_remote_render.py`](../../../tests/test_frontend_remote_render.py)。
- **外链只报逻辑目标名**：`openTarget('home' | 'issue' | 'docs' | 'announcement' | 'download')`。
  静态目标查 [`core/remote_meta.py`](../../../maaracing_master/core/remote_meta.py) 的
  `EXTERNAL_TARGETS`；`announcement` 用本进程最近一次校验通过的远程地址；`download` 由后端按
  请求携带的下载源 / 版本渠道两个枚举现算发布页（CNB 列表、GitHub latest 或全量列表），
  前端不持有、也不传递可打开的 URL。
- `index.html` 里 `data-link` 的属性值**就是目标名**。新增 `data-link` 静态入口必须同时在
  `EXTERNAL_TARGETS` 里登记，否则静态锁红（名字对不上时按钮点了没反应，属静默失效）。
- **更新源与渠道是偏好，不是 URL**：关于页的齿轮浮窗里选 CNB / GitHub 与稳定 / 测试渠道，只向
  `update_set_source` / `update_set_channel` 传枚举；地址由壳从安装树内随包配置读取，前端不持有、
  也不传 URL。浮窗里还能开关后台自动检查（`update_set_auto_check`），开关与选择都以快照回显。
  所有回包（含后台推送）经同一个 `renderSnapshot` 落到版本卡与提醒点，旧快照由 `revision` 守卫丢弃。
- **浮窗开窗动画由 `hidden` 切换触发**：`.update-settings-popover` 在元素自身挂 `upd-pop-in`
  （原点钉右上角、从上方 6px 落位），`display:none → block` 时动画自会重播，JS 不加类、不用
  `@starting-style`；关窗仍是立即隐藏——退场动画会把隐藏与焦点归还拖成竞态。减动效走
  `prefers-reduced-motion` 关掉该动画。
- **动作以玩家看到的快照为前提**：下载与「本次更新不再提示」带上渲染时的 `revision`；后台已换目标
  时由壳拒绝，界面提示玩家对新目标重新操作，而不是替旧界面下载 / 忽略新版本。
- **更新提醒点**：宿主快照出现可安装目标（`phase=available`）时，顶部「关于」标签文字右上角亮起橙点；
  勾选「版本与更新」卡里的「本次更新不再提示」后，按目标版本记住（壳的用户数据根），下个版本自动恢复。
  提醒点只做提示，不改变更新入口；显隐由快照的 `dismissed_version` 与 `target_version` 比较得出。

理由：前端持有 `maarm.call()` RPC 能力，远程数据一旦能形成 XSS，就会顺着 RPC 放大成
「可信程序替攻击者打开任意站点」。两层防线各自独立成立——渲染层不把数据当标记解析，
RPC 层不信任调用方给的地址。

## 首次启动预热遮罩（冷启动专用）

GPU 光栅下，首访的绘制组合要现场编译着色器，表现为切页/弹窗 100–250ms 的帧停顿。
壳在冷态（无预热标记、版本变化或着色器缓存被清）时给页面地址追加 `?warmup=1`；
`index.html` 头部的内联脚本按这个参数决定是否保留 `#boot-overlay`——**热启动在首帧前
就给根元素加 `boot-skip` 隐藏遮罩，不会闪一下**，也不产生任何等待。

冷启动时 `app.js` 的 `runBootWarmup()` 在遮罩后依次绘制主控/数据/设置/关于四页，
再按 `window.MaaRM.warmupSurfaces` 跑各模块自己登记的弹窗 / 子页预热面（`registerWarmup`，按
`order` 排序）。**新增弹窗或子页入口时在它自己的模块里登记一行**——
Chromium 不提供待编译清单，漏登记只影响该弹窗首次打开的流畅度。弹窗会等各自的异步
内容真正出现再关闭（占位文案「正在读取…」不算就绪）；每步完成推进一次进度条（最终停在
92%，收尾补满），全程有 1.2 秒保底时长。进度表达的是**预热步骤的完成度**，不是着色器条数。

预热有总时限（12 秒，从脚本开始执行算起）：到点即使某一步还在等，也先释放界面，且不再
启动后面的步骤。只有全部步骤都画完才经 `chrome.webview.postMessage({type:'warmup-done'})`
通知壳落标记（`.render-warmup.json`，内容为运行时版本 + 壳版本 + 时间）；单步失败（抛出、
返回 `false`，或该面自己的数据回错）、初始化失败、超时或由时限兜底释放，都留在冷态，下次启动重试预热。

**收尾只有一个入口**：正常走完与时限兜底谁先到谁收尾（`finishBoot`），后到的直接退出。
否则晚到的初始化会再开一张启动体检，并把用户已经打开的弹窗顺手收掉。

遮罩期间顶栏 / 正文 / 底栏设为 `inert`：遮罩挡得住鼠标，拦不住 Tab——焦点落到被遮住的
「开始」上按回车就会发出启动请求。收尾时统一解除。

预热只关闭**自己打开的那一张**弹窗（调用入口把弹窗句柄交回来），不按 Esc 关最顶层——
启动体检等别人打开的提示不会被误关。等待后端回包才出现在弹窗，开窗前会先问一句「遮罩是否
已被总时限放行」：放行后到达的回包直接放弃，不再在用户眼前闪一张自己的窗。

## 首次引导（声明门与聚光灯，`js/onboarding.js`）

预热遮罩撤下后由本模块接管，状态全部存在后端 profile（`get_onboarding` /
`onboarding_event`），前端不落盘，每完成一步立即上报——强杀后最多重看一步。

- **声明门**：5 秒阅读门槛；拒签向宿主发关窗指令；同意按钮点下即锁，避免双击叠两层；
  老用户与「已完成引导的人重签新版声明」都只补声明，不进过渡页。
- **过渡页**：纯色底 + 大号状态球，点「开始」后球缩到第一步的位置。
- **聚光灯步骤**：打开任务管理 → 加「启动游戏」→ 加「关闭游戏」→ 确认关窗 → 设置页 →
  运行环境。步骤 id 与 `sidecar._ONBOARDING_STEPS` 一一对应，顺序由
  `tests/test_sidecar_onboarding.py` 对齐断言锁定。
- **跳过规则**：队列里已经有的加任务步骤直接跳过；结果等待窗口按步骤给（加任务 6 秒、
  环境中心 8 秒），慢回包不会误记。
- **重复点击**：结果在途或 600ms 内点过同一目标时，捕获阶段拦下，避免把刚加入的任务
  又点掉（加任务卡片是点一下加入、再点一下移出）。
- **键盘**：Tab 切页、Esc 关窗导致目标消失时，把界面拉回当前步骤；引导期间的错误提示
  提到遮罩之上（`body.onb-tour-active`）。

## 图标规范

- **唯一真源是 `icons.js`**（`window.MaaRMIcons`）。数据格式为 IconNode
  （`[标签, 属性]` 元组数组，与 Lucide / morphicons 兼容）。
- **UI 图标一律来自 Lucide**（当前锁定 v1.45.0，ISC 许可，声明见仓库根
  `THIRD_PARTY_LICENSES.md`）。新增图标：到 <https://lucide.dev> 找同名图标，
  把 `<svg>` 内的几何元素转成 IconNode 拷入 `icons.js` 的 `LUCIDE` 分区并注明来自 lucide；
  **禁止脱离真源随手画**。Lucide 确无对应图标时，放入 `CUSTOM` 分区，须按 Lucide 规格
  绘制（24×24 网格、`fill="none"`、stroke-width 2、round linecap/linejoin），并注明来历。
- **渲染方式**：
  - 静态 HTML：写占位 `<i data-icon="图标名" ...>`，app.js 启动时 `MaaRMIcons.hydrate()`
    替换为真 `<svg>`（占位元素上的 style/class 会搬到 svg 上）。
  - JS 动态模板：`${MaaRMIcons.svg('图标名'[, {class: '...'}])}`。
  - 变形动画：`MaaRMIcons.node('图标名')` 取 IconNode 喂给 `<morph-icon>`。
- **不属于图标系统的两类图形**（刻意排除，勿迁入 icons.js）：
  - 窗口标题栏 chrome（最小化/最大化/关闭，自绘 10×10，模拟 Windows 原生标题栏度量），
    留在 `index.html` 原位；
  - 性能走势图（`perf-spark` 内联 polyline），是数据可视化不是图标。
- **实心媒体图标**（`media-play/pause/stop`，实心是媒体控件惯例画法）不参与变形动画，
  `MaaRMIcons.node()` 对其直接抛错。

## 图标动画（morphicons）

- `vendor.morphicons.js` 是 morphicons v1.7.1（MIT）的 vendor 摊平版：上游 dist 的 5 个
  ESM chunk 机械合并为经典脚本挂 `window.MorphIcons`，未改动函数体。摊平是必须的——
  上游是相对 import 的多 chunk ESM，`file://` 页面下模块静态 import 会被拦截。
  **升级时重新摊平，勿手改本文件函数体**。
- 用法：`<morph-icon reduced-motion="user">` + `el.icon = MaaRMIcons.node(...)`
  （换 icon 即弹簧变形）；`defineMorphIcon()` 已由 rpc.js 启动时调用。
- 现成用例：数据页「实时预览」放大/还原按钮（scan ↔ shrink）；
  主控页日志复制按钮的结果反馈（copy ↔ check / x，见 `js/log.js`）。
  成就系统等后续动画场景直接复用这套模式。

## 键盘可达性（免维护约定）

- **焦点环**：style.css 顶部一条全局 `:focus-visible { outline: 2px solid var(--maarm-primary) }`
  覆盖所有交互元素；`:focus-visible` 只在键盘/程序化导航时命中，鼠标点击不出环，
  所以**控件类里不要再写 `outline: none`**。特例只允许改偏移：
  窗控按钮贴屏幕边缘用 `outline-offset: -2px` 内收。
- **模态焦点陷阱**：`openModal`（js/modal.js）自带——开卡聚焦卡内第一个可聚焦元素、
  Tab/Shift+Tab 卡内回环、关闭归还焦点、`role=dialog + aria-modal + aria-labelledby`。
  经 openModal 的弹窗零成本继承；自绘浮层若要做陷阱，参照其实现而不是另起一套。
- **整页层焦点陷阱**：成就管理 `#ach-sheet` 与工具子页 `#tool-sheet` 各自把 Tab/Shift+Tab
  圈在层内（层下面仍是被覆盖的页面）；有弹窗时让弹窗自己管焦点。工具子页由
  `js/tool-sheet.js` 统一开合、归还焦点与 Esc 关闭。
- **开关 aria 接线**：`.option-row` 结构里的 `.maarm-toggle[role="switch"]` 由
  `wireSwitchAria`（js/settings.js）按结构自动挂 `aria-labelledby`/`aria-describedby`
  （标题/说明没有 id 时，从开关自身 id 派生 `-label`/`-desc`）。**新开关只要按 option-row
  既有结构写、开关带 id 即可**，不要手写 aria 属性；标题/说明自带 id 时原样保留——文案若
  会被程序改写（如录制开关随驾驶模式换说法），那些更新函数要靠这个 id 找人。函数幂等，
  静态启动跑一次、模板重渲染在 `bindModulePages` 再跑一次。
- 配置面板里由 `js/config-panel.js` 动态生成的开关不走上面的模板接线，渲染器自己生成
  唯一 id 挂 aria（见下节）。

## 模块配置面板（插件声明、宿主渲染）

- 面板内容来自 `get_module_config` 的 `_ui`：模块用类属性声明 `CONFIG_UI_CONTRACT`（整数版本，扩控件类型时递增）与 `CONFIG_UI`（有序分组字段：开关 / 分段 / 下拉 / 数字 / 滚轮计数器 / 文本），`config-panel.js` 按类型通用渲染；壳不认识任何模块字段。字段键必须在该模块 `DEFAULT_MODULE_CONFIG` 内；字段显隐走 `visible_if`，组内字段全部隐藏时整组一并隐藏（标题、分隔线与字段跟着走，不单独声明）；下拉存值已不在候选集时，通用补显为「无（原选项已失效）」。
  契约白名单重建、字段合法性裁剪与状态机（`none/ok/partial/invalid/unsupported_version`）由
  [`core/config_ui_contract.py`](../../../maaracing_master/core/config_ui_contract.py) 唯一承担，经
  [`core/sidecar.py`](../../../maaracing_master/core/sidecar.py)（`_attach_config_meta`）与 `core/base.py` 钩子（`config_choices` / `config_summary` / `config_status`）下发，前端不再二次解释；回归锁见 [`tests/test_config_ui_contract.py`](../../../tests/test_config_ui_contract.py) 与 [`tests/test_frontend_config_panel.py`](../../../tests/test_frontend_config_panel.py)。
- **布局归宿主（硬约束）**：插件只声明字段语义（类型、标签、说明、范围），行结构、分组缩进、
  间距、控件尺寸和数字胶囊外观全部由 `style.css` 的 `.cfg-group` / `.cfg-row` 系与
  `config-panel.js` 决定。模块不得带 CSS、内联样式或自带 HTML（契约白名单也不接受）；
  新增控件类型必须同时补契约、渲染分支与结构锁，不允许在模块侧临时拼布局。
  - 行：标签列 96px，控件紧贴标签后，说明独占一行横跨字段栏（不再挂在标签旁或控件下方）。
  - 组：组标题缩进 12px，字段行再缩进 12px；组间用分隔线加更大的上方留白分开，标题紧贴
    自己的第一行。**不提供折叠分组**——折叠会把“有哪些设置”变成需要主动展开才知道的信息。
  - 数字：`number` 与 `stepper` 都渲染成同一副 36px 数字胶囊（− / 读数 / 单位 / + 一体），
    实现只有一份，见下节。行结构仍归这里，胶囊本身归 `js/number-pill.js`。
  - 回归锁：`tests/test_frontend_config_panel.py::test_panel_layout_is_host_owned`。
- **数字胶囊（`number` / `stepper`，`js/number-pill.js`）**：宿主全部数字字段的唯一实现，
  `window.MaaRM.numberPill.create(...)` 挂到任意容器上（插件面板、内置步骤都用它）。点数字
  原地编辑（回车/失焦落定，Esc 撤销），输入框宽度随位数增长；每列一个 rAF 弹簧模拟
  （高位错峰起步），速度越大模糊越重；± 可按住加速连滚（0.7s 后 ×5、1.4s 后 ×10）；数字窗
  竖向拖拽带惯性甩动；键盘走 spinbutton 语义（方向键 / PageUp·Down / Home·End）；列随位数
  自动收展。外观移植自 21st.dev 的 Rolling Counter（MIT，作者 Syed；vanilla JS 重写）。
  **滚动档不是声明的，是算出来的**：`model.canRoll` 要求非负整数上下限 + 整数步长 + 有 max
  才滚；小数或缺上限的字段退化成同一副胶囊的常驻输入档（`--plain`，数字不滚，仍可点进去输入），
  所以契约里 `number` 与 `stepper` 的差别不影响外观。
  **写后端一律等弹簧收敛（动画落定）才 savePatch**——连滚/拖拽期间只在本地滚动，不逐变化发请求；
  点数字编辑的落定同理，换卡片重建解得先 `destroy()` 旧实例。
  字段可带 `unit_seconds`（每单位配置值的预计秒数，数值来自插件），说明行前缀的
  「预计用时约 X」按当前值即时乘算；值为 0 表示不限，显示「不限轮数」不出估计。
  **尺寸与圆角全走控件刻度 token**（`--maarm-control-h` / `--maarm-num-cell-h` /
  `--maarm-num-col-w` / `--maarm-num-radius`），JS 只写「第几格」`--slot`，像素换算在 CSS
  的 `calc` 里——改高度或列宽只动 `style.css` 一处。
  回归锁：`tests/test_frontend_config_panel.py` 的滚轮专项、
  `test_numeric_fields_share_one_pill`（两种类型共用同一实现）与
  `test_number_pill_dimensions_come_from_tokens`（尺寸只从 token 来）；
  纯逻辑（clamp / 位数 / 可否滚动 / 读数文本）由 `tests/js/number_pill_model.test.mjs` 覆盖。
- 资产安装：插件 manifest 声明 `ASSET_INSTALLER` 时，面板额外显示一行安装入口（按钮文字与缺失提示来自插件的 `ASSET_INSTALLER_LABEL` / `ASSET_INSTALLER_MISSING_HINT`，宿主不认识模块语义）及进度、取消与错误；入口紧跟字段组、排在状态行之前，空状态行不占位。显隐由 `ASSET_INSTALLER_VISIBLE_IF`（与配置字段同一套条件结构）按当前配置求值，条件不满足时整行隐藏并停掉轮询。已装好且安装器声明可删除（`can_remove`）时，按钮改为「删除<名词>」，删除前弹确认；包内自带或手动解压的权重没有受管目录，不显示该入口。数据来自 `install_asset_status/start/cancel/remove`，前端只传模块 id，不传 URL、目标路径或哈希，旧 revision 的响应丢弃。安装器由插件实现，宿主只做白名单转发与生命周期协调。
- `partial`：渲染可用字段，顶部一行「部分配置项声明无效，详见日志」；`invalid` /
  `unsupported_version`：只显示宿主提示、不渲染控件；`none`：面板区留空（按设计）。
- 数据约定：`_choices` 填下拉（表单里的 `choices` 只是引用键）、`_summary` 是任务卡 chips、
  `_status` 是面板状态行、`_rev` 是配置修订号——比已应用版本旧的响应一律丢弃。
- 时序：同卡保存串行，保存中再改合并成 pending；列表重建时 `configPanel.reset()` 递增代际，
  旧卡在途回调作废、不写已卸载节点。纯逻辑在 `js/config-panel-state.js`，由
  `tests/js/config_panel_state.test.mjs`（node --test）覆盖。
- **写入类操作静默反馈**：界面反馈只承载「阶段进度」与「影响本次结果的异常」。所有写入类操作（配置保存、权限优化、忽略提醒等）成功一律静默——保存成功后状态行回落到模块声明的 `_status`，不得闪「已保存」等成功回执或播报 toast；失败走行内红字停留（落盘失败仅在 sidecar 记 WARNING，界面不假装知道写盘结果）。模块的 `config_status()` 不得用 `warn` 级报正常状态，正常状态归任务卡摘要与控件本身。实现见 [`js/config-panel.js`](../../../apps/MaaRacingMaster.Shell/frontend/js/config-panel.js)（`runSave`）、[`js/settings.js`](../../../apps/MaaRacingMaster.Shell/frontend/js/settings.js) 与 [`js/rpc.js`](../../../apps/MaaRacingMaster.Shell/frontend/js/rpc.js)。
- 安全：动态文本一律 `textContent`，渲染器不拼 HTML；契约的白名单重建在校验侧完成，前端
  不再二次解释模块内容。
- 内置步骤（启动 / 关闭游戏）仍由 `js/run.js` 的 `BUILTIN_FIELDS` 渲染，不走插件 schema；
  行结构复用同一套 `.cfg-group` / `.cfg-row`，数字字段同样挂 `js/number-pill.js` 的胶囊，
  视觉与模块面板一致。

## 底栏状态行与 PEEP 标题栏（`js/status-label.js`）

两个窗口的运行阶段统一由 `runPhase(d, localStopping)` 判定（`stopping` / `running` / `idle`）：
执行体或 worker 仍在跑、且后端 `get_status.stopping`（停止请求已置位、尚未收尾完）或本地点击
停止的乐观标记 `localStopping` 为真时先落 `stopping`，界面显示「停止中...」与状态球 `stopping`；
否则有运行态落 `running`。运行中文案取词由 `activeLabel(d)` 负责：先取模块自报阶段名，没有阶段
就取运行项名（`queue_run.current_name`）；仍取不到则主底栏回落「运行中...」。主底栏「停止」按钮
点击瞬间本地切「正在停止」并置灰（`.is-stopping` 保持警示色），发送失败清乐观标记并还原到最近一次
状态快照；轮次退出（`idle`）后清乐观标记并回落「停止」禁用态。

- **不显示调试流归属**：`debug_stage` 是导航图此刻在试的节点名（如
  `startup.popup.close_x`），读作「在匹配哪个控件」，界面上没有含义；它仍在 PEEP
  画面底带与调试索引 `index.jsonl` 里。
- 没有细分阶段的运行项（内置步骤，以及 `STAGE_ORDER` 留空的模块）由卡片自己写明不分阶段，
  状态行给运行项名即可。
- 回归锁：`tests/js/status_label.test.mjs`（纯逻辑）与 `tests/js/run_stop_feedback.test.mjs`（驱动正式 `run.js` 的点击与轮询时序），由 `tests/test_frontend_js_logic.py` 统一经 node --test 运行。

## 文字扫描光效（`.maarm-text-scan`）

给任意文字元素加 `.maarm-text-scan` 即生效，无需额外 DOM。两层背景裁进文字：底层铺基色、
上层是一条高光带，动画只平移高光带的 `background-position`；默认 6s 周期里前 1.8s 扫过一次、
其余静止，速度与频率刻意压低，供长时间驻留的提示文字使用。`prefers-reduced-motion: reduce`
下退化为静态文字。

- 现成用例：底栏状态文字——`app.js` 的 `setStatus` 在运行中挂类、结束时摘掉。
- 现成变体：`.maarm-text-scan--rave`（动态彩虹字 + 白光束 + 色相流转），默认不启用，加类即用。

可调项（全是 CSS 变量，元素内联或派生类覆写）：

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `--maarm-scan-base` | `currentColor` | 基色，默认继承元素自身文字色 |
| `--maarm-scan-beam` | `#FFFFFF` | 光带色 |
| `--maarm-scan-angle` | `100deg` | 光带倾角 |
| `--maarm-scan-half` | `5%` | 光带半宽（相对光带层） |
| `--maarm-scan-span` | `250%` | 光带层宽度倍数：越大光带越细，≥200% 才扫得完 |
| `--maarm-scan-cycle` | `6s` | 周期时长 |
| `--maarm-scan-timing` | `linear(0, 1 30%, 1 100%)` | 周期内节律：前 30% 走完行程、其余静止 |
| `--maarm-scan-hue-cycle` | `6s` | 附加动效「色相流转」的周期 |
| `--maarm-scan-anim` | 只有扫描光带 | 动效清单，要叠加附加动效就覆写它 |
| `--maarm-scan-base-layer` / `--maarm-scan-layer` | 由上面几项合成 | 底层 / 光带层的整层渐变，换配色写到这一层 |
| `--maarm-scan-rainbow-l` / `--maarm-scan-rainbow-c` | `0.7` / `0.16`（仅 `--rave`） | 彩虹字的 OKLCH 感知亮度 / 彩度 |
| `--maarm-scan-weight` | `600`（仅 `--rave`） | 字重，小字号彩色字的可读性靠它 |

### 彩虹配色走 OKLCH 的原因

RGB 色标或 HSL 拼出来的彩虹，各色相的真实亮度差很大（黄显亮、蓝显暗），横铺一行就是
「明度忽明忽暗」。做法是写进**感知均匀的极坐标空间 OKLCH**：固定感知亮度 L 与彩度 C，只让色相
绕一圈——`linear-gradient(90deg in oklch longer hue, oklch(L C H), oklch(L C H))`（两个色标
同色相 + `longer hue` 即走满整圈）。逐列实测行内 OKLab 感知亮度极差（900×40 条带）：

| 配色 | L 极差 | 平均彩度 |
| --- | --- | --- |
| RGB 色标彩虹 | 0.281 | 0.188 |
| HSL `longer hue` | 0.471 | 0.225 |
| **OKLCH L=0.70 C=0.16** | **0.024** | 0.153 |
| OKLCH L=0.70 C=0.24 | 0.089 | 0.190 |

C 不能拉太高：超出色域的颜色会被浏览器裁回 sRGB，而裁剪会连带改变亮度（C=0.24 那行的起伏就是
裁出来的）。0.16 已接近实测不触发裁剪的上限。

### 动态版走色相角，不走 `filter: hue-rotate()`

`filter: hue-rotate()` 是线性矩阵近似，实测把色相转到 120° 时上面那条 0.024 会涨到 **0.117**，
明度抖动又被请回来。动态改用注册过的自定义属性承载色相角：

```css
@property --maarm-scan-hue { syntax: '<angle>'; inherits: false; initial-value: 0deg; }
@keyframes maarm-text-scan-hue { from { --maarm-scan-hue: 0deg; } to { --maarm-scan-hue: 360deg; } }
```

色相角写进渐变色标，动画每帧重算彩虹，明度与彩度不动（各相位实测恒为 0.024）。未注册的自定义
属性无法平滑插值、只会跳变，`@property` 是前提。整套需要 Chromium 111+ 的渐变颜色插值
（`in oklch longer hue`）与 `@property`；WebView2 常青自动更新，实测 Edge 150 全部支持。

### 小字号彩色字的坑

11px 彩色细笔画会被抗锯齿冲淡，肉眼近乎灰／透明：同一款彩虹 11px 发灰、22px 转深、44px 才饱满，
且不经本效果、直接 `background-clip: text` 的对照组同样发灰——与效果实现无关。对策是抬字重
（`--rave` 默认 600），换更深或更饱和的配色救不回来。

### 合成层上的文字代价

元素一旦被提升为合成层（`will-change`、3D 变换、透明度过渡、常驻动画等），浏览器会关闭
ClearType 式次像素抗锯齿，文字转灰度渲染；字号越小越明显（实测 18px 锐度约降一成，12px
约降两成半）。这是文字管线的固定代价，不是可修的缺陷，换 WebView2 版本也不变。

当前引擎（Edge 157.0.4341.60，`--headless=new` 实测）的边界：

- 平移类动画（2D / 3D、整数或分数像素偏移）已被合成器像素对齐，不额外发糊；逐帧做
  物理像素对齐没有收益。**切页 / 子页进场不要给滚动容器内的卡片加 `filter: blur`**：
  卡片会被单独提层，模糊缓存层在滚动时与内容错位（渲染遮罩错位），文字也只该走位移 + 透明度。
- `scale` 动画「进行中」是唯一持续的重采样糊（约 −35%），稳态会重新光栅并恢复；含文字的
  元素进场 / 退场用位移 + 透明度。
- 透明度过渡全程安全。
- `preserve-3d` 加背面预旋转的卡面里，面内逐帧重绘会让糊度累积，翻面重建光栅时重置；
  这类卡面不放持续动画。

要文字全程锐利，只能让它待在平面层、不参与任何变换——是否值得为此放弃 3D 动效属于设计
取舍。机制判决与测量方法（实验体 `webview_text_sharp_motion` 随实验退役、从未进 master，
条件与读数凝练于此）：headless 截图变体矩阵（重绘 vs 合成 × 整数/分数偏移 × scale 中间态），
糊度标尺 lap_var 经已知真值高斯模糊标定（σ=0.3/0.6/1.2 时 6105→4576→2015→202 单调下降）；
判决读数——scale 动画进行中发糊 3680 vs 暂停中间态 5658（−35%）、transform 居中糊于布局
居中 1654 vs 2274（12px 文字）、整数 dsf 下分数偏移不额外糊（7360==7360）。

### 自己写变体

把光带换成一道等亮度彩虹窄带（色相只取一段，明度彩度仍恒定）：

```css
.my-scan-rainbow {
  --maarm-scan-layer: linear-gradient(100deg, transparent 42%,
    oklch(0.70 0.16 20) 46%, oklch(0.70 0.16 90) 50%,
    oklch(0.70 0.16 200) 54%, transparent 58%);
}
```

## 运行日志卡片

主控页右栏由 `js/log.js` 渲染，数据源是 `fetch_logs` 的**结构化事件**（实现真源 [`core/logger.py`](../../../maaracing_master/core/logger.py)，回归锁 [`tests/test_logger_records.py`](../../../tests/test_logger_records.py)、[`tests/test_fetch_logs_contract.py`](../../../tests/test_fetch_logs_contract.py)）。记录为唯一事实源，文件与 GUI 均只是投影；前端严禁从文本内容推导层级或状态。

### 生态参照（MaaAssistantArknights 官方客户端）

信息密度按 MAA 官方客户端的日志面板校准（一手源码：`AsstProxy.cs` 的任务开始/完成写入、
`TaskQueueViewModel.cs` 的日志投递）：

- **任务即卡片**：任务开始开一张卡，完成把「完成任务 + 用时」追加到同一张卡；不是扁平调试流。
- **成功静默**：连接成功、子步骤开始/完成多数不写；只写状态跃迁、结果和有语义的进度点。
- **跳过不是失败**：先写原因（如「周计划今日未勾选」），再写「任务跳过」，普通色、不单独开卡。
- **进度在事件点写**：战斗开始写次数，掉落写累计，进设施写「当前设施」；不按帧刷。
- **连接诊断每次一组**：连接模拟器、最快截图耗时等短行常显，超过可行动阈值才升级为警告。
- **失败必显**：任务出错写红色行并附截图；结束给总用时与失败清单。

### 日志层级（L1 / L2 / L3）

- **L1（任务卡）**：`group_start` 建卡，卡头 = 左侧状态位 + 「开始任务：模块名」
  （`fields.module_name`，旧组回退 `title`）+ 右侧开组时间。`group_end` 时状态位**原地改写**
  为终态词（完成 / 失败 / 未完成，色随 `outcome`）、时间**原地改写**为「共用时 X」
  （`duration_ms`）。运行中持续展开；收口时收起，失败保持展开。卡头可点、整卡折叠，机制
  复用容器卡那套（`.log-section-head` + `--expandable`/`--open`），不另写一套：空卡不给
  可点承诺，展开走同一套高度过渡与悬浮提示。
- **L2（阶段块）**：`group_start.fields.parent_group_id` 指向父任务卡时建阶段块，嵌进父卡
  卡体；头 = 「开始第 N 轮模块名」（`fields.round_no` + `fields.module_name`）+ 开组时间，
  **不回写终态与用时**；正文是阶段成果汇报（`fields.layer == "report"`，只追加不改写）。
  L2 本身就是成果：开始句与成果句常显。**块头同时是本阶段细则的折叠开关**（计数胶囊在时间
  左侧，L2 展开即露出 L3，不另起一行细则标签）。父卡不在场（开组记录被环形缓冲冲出）时按
  L1 卡渲染以保住终态。
- **L3（细则）**：组内其余正文（含缺字段历史正文与宿主 `step` 记录）默认折叠，挂到它
  **之前最近一条汇报**；还没有汇报时落「过程记录」折叠区（L2 挂在块头下、L1 卡内单起一行
  降级样式；实时建、默认折叠、之后不搬动）。只有错误行自动展开。归属即时完成，没有待归属
  队列。

**分类判据**：玩家需要知道「做了什么、结果如何、为什么停下」的进 L2——任务内部阶段的
开始与结束都是 L2 汇报；框架装配、扫卡计数、重扫、识别细节、画面无更新等证据进 L3。
**纯导航动作（点击、跳转、等待）不写汇报**：点一下就多一条 L2 会把结果淹没。L2 的结果句
要交代 L3 告警的影响。

**前端边界**：只读 `fields.layer` / `parent_group_id` / `diagnostic`，不按级别、文本或行序
推导层级与状态（级别只决定行文字色；`report_status` 不再渲染行内徽章）。
`fields.diagnostic == "capture_stale"` 的散行在「其他日志」内同一会话、同一 `run_id` 下
连续可见时，由首条承载后续细则；其他可见行、卡片边界或截断结束本段，原始事件仍进复制与导出。

### 文案纪律

- 一句说清发生了什么、结果如何，必要时给数量；不拼接字段，不用「·」或 `key: value`。
- 正文不带来源前缀——卡头已经说明模块；卡头与正文不互相复述（模块、轮次、终态、用时）。
- 删掉后读者少知道什么的说明一律删掉；卡头副标题只留区分同名卡片的标识。
- 汇报只追加不改写；L2 结果句交代影响，技术证据放 L3。

其他不变量：

- **宿主生命周期组不建卡**：`kind=lifecycle` 的组（运行启动/运行收尾）只承载归属，
  前端不建卡、不打断散行序列，组内行按「其他日志」门槛处理（纯 INFO 静默，
  WARNING+ 可见，ERROR 展开）。区分只读协议字段 `kind`，不按标题或文本特判，不给它挂状态徽章或承载进度；组事件、组号、文件投影与复制文本中的 `GROUP-START` / `GROUP-END` 仍完整保留。实现见 [`core/controller.py`](../../../maaracing_master/core/controller.py)（`_run_group`）与 [`js/log.js`](../../../apps/MaaRacingMaster.Shell/frontend/js/log.js)（`renderEvents`），回归锁见 [`tests/test_controller_run_groups.py`](../../../tests/test_controller_run_groups.py)。
- **散行进「其他日志」容器卡**：
  无 `group_id` 的散行不铺成裸文本——相邻的合并进一张容器卡，开出任何组卡（含无头组匿名卡）
  即断开、后续散行另起一张。**容器卡绝不挂 `outcome` 徽章、绝不按最坏级别或内容推导状态**（仅按相邻性切段）。
  读侧叙事视图规则：
  1. **容器卡渲染门槛与 `failure`/ERROR 自动展开**：纯 INFO 容器不落 DOM（设置回显、注册表优化、静音边界等家务行只进复制与文件），容器卡含 ≥1 条 WARNING/ERROR 行才落 DOM 并把此前缓冲行按原时序插入；**仅含 ERROR 行或截断提示时展开**（WARNING-only 容器卡渲染后保持折叠，卡头计数为唯一在场信号）。组卡仅 `group_end` 的 `outcome == "failure"` 且有正文时自动展开（`warning` / `incomplete` 由卡头徽章承载信号、保持折叠；空身卡不展开）；截断提示无条件可见。
  2. **读侧叙事不裁剪数据源、禁前端特判放行 INFO**：组卡正文不做行级裁剪；数据通道、文件日志与复制保持全量 INFO+（隐藏行只是不渲染，不得在数据通道裁掉事件）。前端**禁止按行文本特判放行个别 INFO**（「用户相关 INFO」放行只能走生产侧显示类别标记协议）。能归组的行必须在生产者侧归组，容器卡不是漏归组的兜底。
  3. **一个位置一种承载**：卡头看词（徽章），正文看色（级别色由正文行承载，展开回看细节）；无关键词着色、无彩点、无色条。
  实现见 [`js/log.js`](../../../apps/MaaRacingMaster.Shell/frontend/js/log.js)（`_bareSection` / `_bareDrop` / `appendLogs` / `renderEvents`），回归锁见 [`tests/test_log_attribution.py`](../../../tests/test_log_attribution.py)、[`tests/test_controller_run_groups.py`](../../../tests/test_controller_run_groups.py)、[`tests/test_frontend_remote_render.py`](../../../tests/test_frontend_remote_render.py)。
- **可点性与内容一致**：首条正文落进卡体时 `addRow` 才挂 `.log-section--expandable`
  （指针光标 + 悬停底色 + 「N 条」计数胶囊）；空卡不给可点承诺，也不显示展开箭头。
  建卡即 `bindSectionToggle`（正在写入的卡也要点得开）。
- **标题溢出**：nowrap + 右缘渐隐（`mask-image`），悬停卡头慢速展卷露全文（进 2.8s /
  出 0.4s）；`fitTitles` 每卡只测一次（`dataset.fit` 去重）。reduced-motion 下不滚动，
  全文出口退到卡头 `title`。
- **展开动画**是正文高度过渡（`height: 0` ↔ `auto`），靠 `interpolate-size:
  allow-keywords`（Chromium 129+，WebView2 常青）；不支持时退化瞬时开合，版式不受影响。
- **只在已贴底时才自动跟随**：贴底判定必须在追加之前取（追加会抬高 `scrollHeight`）。
  回顶按钮随位置换向：贴底→去最旧（顶部），翻上去→回最新（底部），不溢出不出现；
  smooth 滚动在遮挡的 WebView 里会被合成器挂起（探针实测），`_scrollLogs` 带 600ms
  未动兜底瞬移。
- **一切动态文本经 `textContent` 落 DOM**，无 innerHTML 注入面（静态锁
  `tests/test_frontend_remote_render.py`）。**复制文本由 `_records` 记录拼装**
  （`#seq ts LEVEL [g=id] msg`，fields 逐行 `key: value`，组开合标 GROUP-START/END），
  与文件日志的 `::group::` 标记和环形序号可对照；旧 sidecar 回退 `dataset.raw`。
  复制不受叙事视图渲染门槛影响：被隐藏的家务行照常进复制事实源。
- 浏览器侧验证（无 WebView2 桥）：定义 `window.chrome.webview` 桩（`postMessage` 收
  `{type:'call',callId,method}`、异步派发 `{type:'response',callId,ok,data}`）+ 脚本化
  `fetch_logs` 批次，即可用真 `rpc.js`/`log.js` 渲染审计（探针手法同 `冒烟验证` 节）。

## 模块选择子页（选卡网格）

主控页「管理模块」打开 `#tool-sheet` 的模块选择子页（与成就管理同一套整页层，页头是返回 +
面包屑 + 全部 / 已入列 / 未入列筛选），不是弹窗。渲染在 `js/run.js`（`galleryCellHtml` /
`renderGallery` / `renderManagePage` / `openManageModal`），选中态的极光在 `js/aurora.js`，
样式在 `style.css` 的 `task-gallery-*` 与 `#tool-sheet[data-page="modules"]` 两块。几条别改坏的：

- **版式是一档 20px**：页边、列距、卡内边距、卡间距统一 20px（原来 12 与 16 混用），右栏
  340 → 300 让给选卡区。**圆角 12 必须小于卡间距**：半径一大，相邻两卡的圆角就把缝挤成
  两头尖的梭形（中段只剩间距、两端被两个圆角撑开），网格看着像一窝药丸。
- **卡片 16:9，跟着窗口长**：封面原图就是 16:9（16:10 的卡片会左右各裁约 5%）。最小列宽
  窄窗 170px、选卡区宽 ≥ 940px 时抬到 220px；断点按选卡区自身宽度算（容器查询），
  改右栏宽度或间距不用重算。
- **封面由核心下发，前端不认识插件目录**：卡片底图取 `modules[].cover`（核心
  `core/covers.py` 把插件声明解析成 URL），缺省回落初始状态的 `cover_default`。
  前端**不得**拼 `plugins/<id>/resources/...` 这类路径（静态锁 `tests/test_module_covers.py`）。
  换资源加载方式（file:// → 资源服务器）只改核心那一处。
- **三级回退**：专属封面 → 通用默认封面 → 纯渐变底（`--gal-fallback-art`）。封面是 `<img>`
  而不是 `background-image`，因为要能感知加载失败：`error` 事件不冒泡，监听挂在网格的
  捕获阶段。
- **拐角是 squircle（指数 4 的超椭圆），由 CSS 画**：`border-radius: 12px` +
  `corner-shape: squircle`。照片、压暗层、极光画布全部由卡片自带的 `overflow:hidden`
  原生裁切，**不用 clip-path**（clip-path 会把 border / box-shadow 一起裁掉，且每改一次
  半径就要重算一遍路径）。
- **标题只有模块名，且是真字重**：emoji 图标压成白剪影后形状认不出，只是噪点，页面上不显示
  （图标仍留在任务卡的模块摘要里）。字号 14px / 字重 600，**不叠文字投影**——原来 15px/700
  再压一圈 6px 模糊投影，笔画被糊第二圈，看起来像合成粗体；可读性交给底部压暗层。
  右侧留 60px 给角标，未选中也按这个宽度排版，切换选中时标题不跳。
- **选中 = 角标 + 极光，不再有描边**：右下角是「圆圈 + 对勾」，两者的布尔隔开靠同一个
  mask——圆的笔画被对勾挖开，所以挖口永远贴着笔画；掩膜 id 带模块 id，各卡互不引用。
  红色只有一处：卡片里一片 WebGL 画布（`js/aurora.js`），色散折叠光帘贴底流过，悬停时
  加亮一档，`prefers-reduced-motion` 下只画一帧。**选中即出现，不做淡入或生长**——「长出来」
  的过程本身就会被看成闪一下。放弃描边及其生长动画：那套几何要从底边中点爬到顶边中点，
  正是「描边和红光糊成一条带」的另一半原因。
- **只有图片与极光动**：选中时底图推近（放大带一次过冲、缩小平顺）、扫描带扫过、极光起亮；
  卡片本身不缩放、文字不做动画（整块跟着弹会像果冻，缩放最终态还会让文字长期处于
  非整数倍拉伸而发虚）。
- **极光的 WebGL 上下文随子页关闭释放**：`sync(root)` 按选中类差量挂载 / 卸载，
  子页清理函数里调 `reset()`——页收了画布还连着 DOM，不主动放会一直空转。
- **页面里不再补空槽位**：弹窗时代的 3×3 补齐与底部淡出是给「露 2.5 行」做依托；子页没有
  内滚动，补齐反而像可点的添加按钮。网格只渲染真实模块。
- **右栏是运行队列与完成 / 清空**：点卡片、清空都只改页面内的草稿，点「完成」才一次写回
  队列并关闭页面；返回 / Esc 直接丢弃草稿，不再出现「没确认也生效」。「清空」取消全部选择
  但留在页面，可重新挑。首次引导点「完成」走确认步骤。筛选「已入列 / 未入列」按草稿成员即时重绘。
- **队列像日志一样进出**：不整体重排 `<ol>`（节点一出生就是终态，动画没得演），改按模块 id
  差量——新增的行先以 0 高挂上、下一帧再加 `is-in`，靠 `grid-template-rows` 0fr↔1fr 让行卡片
  自己收放（0.30s），编号先落、名字晚 60ms 到；移除的行标 `is-out` 收拢 340ms 后摘除。
  **内边距与分隔线必须放在被裁的那一层里**：留在外层时，行高收到 0 仍会剩约 25px 空带。
  最后一行不出分隔线，由脚本打 `is-last`（`:last-child` 会被退场中的行占住）。
- **两侧都不报数量**：左卡头原来有「3 / 6 已入列」+ 84px 进度条，右卡头有同一个「3 / 6」，
  同一屏把同一个数说两遍；右栏那段「点卡片加入或移出……」的说明也不再占位置——选中态与
  「完成 / 清空」已经说明了怎么用。队列长度由列表自己说明。

## 圆角形状（corner-shape，作用于所有「面」）

`border-radius` 只能画圆弧：它与直边相切，但曲率在切点从 0 直接跳到 1/r，观感是
「到这里突然开始转」。`corner-shape` 让圆角按超椭圆走，切点曲率为 0，而且 border、
背景、outline、box-shadow 都跟着这条曲线——不需要裁切整个元素（裁切会把阴影一起吃掉）。

- **半径要按「等效圆」补，不能按几何跨度补**。非圆弧的拐角会贴着边收，肉眼圆润度远小于
  它的 border-radius。实测（同一半径，按拐角缺口面积折算成等效圆半径）：

  | 取值 | 等效圆半径 / border-radius |
  |---|---|
  | `round`（圆弧） | 1.00 |
  | `squircle` | 0.69 |
  | `superellipse(2.5)` | 0.54 |
  | `superellipse(3)` | 0.43 |

  所以按 1/0.69 ≈ 1.45 补：卡片面 **16px**（等效 11px）、弹窗 **20px**（等效 14px）、
  日志条目 **12px**（等效 8.3px——它是卡片里嵌的小条目，收一档形成内外两级）。
  **只看 border-radius 的数值会误判**：`superellipse(3)` 配 12px 实际只有 5.2px 的圆润度。
- **位置**：`style.css` 末尾的 `@supports (corner-shape: squircle)` 块，作用于
  `.card`（页面卡片）、`.about-hero`（关于页头卡）、`.task-item`（任务卡）、
  `.log-section`（日志卡）、`.maarm-modal-card`（弹窗），以及
  `.task-gallery-cell`（选卡卡片，半径走 `--gal-radius`）。
- **降级**：不支持的引擎整块不解析，所有面继续用 `border-radius` 圆弧，不需要另写覆盖规则。
- **未纳入**：按钮、输入框、徽章、选项卡仍是圆弧（小尺寸下差异不明显）。
- **边界**：静态锁 `tests/test_frontend_corner_shape.py`——必须在 `@supports` 内、半径
  必须按等效圆补、不得出现全站选择器、选卡卡片不得再自算描边路径。
- **漂移复测**：`apps/MaaRacingMaster.Shell/tools/measure_corner_shape.py`。它把 CSS 渲染的轮廓与理论超椭圆逐点
  比对（垂直距离 < 0.5px、面积比 1±0.05）。浏览器升级后跑一次就知道形状有没有变。
  选卡卡片的半径不按等效圆补，而是由版式定：12px（必须小于卡片间距 20px，否则缝被两个
  圆角挤成梭形）——所以它看起来比等效圆算法的其他面更方一点，这是有意的。

## 性能卡（资源磁贴）

数据页左列固定为性能监控卡：两格资源磁贴（CPU / GPU），每格两条走势——灰线是器件总负载，
红线是本程序占它的份额。所有模块共用一套模板（`js/settings.js` 的 `perfCard` / `perfKpiTile`），
实时数值与走势由 `js/perf-card.js` 填充；模块差异只体现在后端下发的行（`perf.rows`）。

- **一块磁贴就是一张图**：右上角是器件大字与型号（64px / 10px，都是弱装饰，不参与读数），
  左上角是器件图标，左下角是读数，曲线与渐变面积铺满整格。
- **走势绘制在 `js/run.js`**：固定 0–100 标尺（两格可直接比大小），窗口 120 点、新点贴右缘进入；
  平滑用单调三次 Hermite（Fritsch–Carlson，不过冲，负载不会被插值画成负数），面积用同色渐变、
  从各自曲线峰顶开始衰减。
- **曲线基线离磁贴底边 4px**：贴边会被裁掉；面积仍铺到格子底部。
- **数字带白色晕影**（`text-shadow`，不是描边）：曲线会从读数上穿过，晕影把字托起来。
- **图标**：CPU 用 lucide 的 `cpu`；lucide 没有显卡图标，`gpu` 在 `icons.js` 的 `CUSTOM` 分区按
  lucide 规格自绘。
- **GPU 的两种不可用**：`gpu.status` 非 `ok` 时数字显示 `--`、型号位显示「无数据」，不画空曲线；
  按进程的占用（`gpu.prog_pct`）没有时不画红线——两条线都靠后端给，前端不猜。

## 数据页看板中心

实现见 `js/dashboard.js`。数据页右栏固定为「看板中心 + 实时预览」。看板中心的主体由任务列表决定：

- **候选集**：`state.queue.order` 中 `kind === 'module'` 且 `has_dashboard === true` 的模块，按任务列表顺序排列；内置步骤永不入列，未加入列表的模块不出现。
- **选中**：会话内显式状态，由左右箭头翻页；队列增删/排序只校正被移出的选中项（夹到原位置的相邻项），不隐式切换。
- **边界**：只有一个看板时翻页器隐藏，卡头只留「看板中心」与模块名胶囊；没有候选时槽位显示空态，下方实时预览保持原位。
- **运行态**：有多个候选时，通往运行中模块的箭头上打绿点，当前看板就是运行中模块时页码转绿；只有一个候选时翻页器隐藏，改由模块胶囊前的绿点提示当前看板正在运行。
- **生命周期**：只挂载并轮询当前看板；数据页不可见时不拉数，切换看板即丢弃在途响应。同一看板的轮询复用同一在途请求——慢于 3 秒的回包不会再被下一轮作废；但数据页重建（换模块、展开任务卡）会换掉看板节点，旧节点的在途请求作废重发，新页不会停在加载态白等一轮。
- **版式**：卡头固定为「看板中心」+ 当前模块名胶囊；主体顶部一行日期说明（取 payload 的 `subtitle`）；统计为一行四列窄条；列表行为「时间 / 正文 / 状态 / 结果」四列，列表上下边界用 8px 不透明度淡出、行间保留细分隔线；卡片高度随内容收缩。

内容统一走 `get_module_dashboard` 的版本化 block 载荷（`stats` / `list` / `text` / `path` / `action` / `empty`）。
`dashBlockHtml` 是唯一渲染入口，所有文本经 `escHtml` 转义；标准动作按钮只把后端白名单里的动作名交回 RPC。
`text` 块渲染为弱化说明，极速狂飙的载荷不含底部说明。`empty` 块是「有看板但还没有数据」的
空态原语（标题必填、说明可选），与「没有候选」空态、空载荷共用同一个生成器——插图框 + 标题 + 说明；
极速狂飙无结算记录时下发。

前端渲染器与后端 `BLOCK_TYPES` 的对齐、候选集口径与统一路由由
`tests/test_frontend_dashboard_center.py` 静态锁定。

## 环境中心子页（设置页）

设置页「运行环境」工具格（`.maarm-tool-btn[data-tool="env"]`）打开 `#tool-sheet` 的环境中心子页；
页头是返回 + 面包屑，正文左主栏三组垂直排列（权限优化 / 可选依赖 / 运行环境），右栏是总览 +
页面定位索引 + 快捷操作。两列各自滚动，右列内容超出时在自己的列内滚，不带着左列走。
定位索引只用编号、组名与计数，不用状态色点；滚到哪组、点到哪组就点亮哪条。

- **权限优化**：注册表优化项（`get_registry_optimizations`），三态卡片
  （待优化/已优化/无需处理）+ 汇总条一键全部；动作 = 优化 / 恢复系统默认，动的是
  Windows 配置。启动体检 `checkRegistryOptimizations()` 只覆盖这批条目——
  **可选项不参与启动提醒**（缺字体的提醒是噪音，缺驱动有启动时机的专属引导）。
- **可选依赖**：收录判据三条同时满足才进——缺失不阻断核心功能、降级路径
  一句话说得清、修复动作可引导；硬前置（.NET / WebView2，缺失即无法运行）不进。
  条目两类来源：**字体由前端自检**（`document.fonts.check('12px "Noto Sans SC"')`
  是渲染层真源，注册表/字体枚举代替不了）；**驱动由侧车检测**
  （`get_optional_dependencies`，ViGEmBus 状态与启动拦截 `VIGEM_BUS_MISSING`
  同源，复用 `gamepad_available()`）。动作 = 引导，外链走逻辑目标名白名单
  （`open_external_url` + `remote_meta.py` `EXTERNAL_TARGETS`：`vigembus` /
  `noto_font` / `webview2`），**驱动类只引导不代装**（内核驱动自动安装越权）。
- **运行环境**：硬前置的维护页，当前只有 WebView2。显示已安装版本与当前界面
  实际使用的版本；两者不一致时提示重启。**不参与启动体检**（不进注册表优化项，
  因此不需要“以后不再提示”，也没有额外弹窗）。动作按状态分流：待重启 → 「重启本程序」；
  已就绪 → 轻量「更新运行时」，不再常驻红色主按钮；读取失败 → 「尝试修复」。同时显示
  EdgeUpdate 上次成功检查的时间；超过 90 天标黄提示自动更新可能已失效、建议修复 Edge。
  更新动作由宿主执行：固定微软官方跳转 → 下载约 1.7MB 引导程序到系统临时目录 → 校验微软签名 →
  静默安装；安装结束立即删除临时文件，下一次更新前再清一遍残留。前端只表达意图，不持有
  地址。微软没有单独的轻量版本查询，点一次「更新运行时」就会下载并幂等安装，不是纯检查；
  界面对此如实标注。重启同样由宿主排程：等待进程等旧进程退出后按同一路径拉起新实例
  （源码与打包共用；dotnet 启动时补回 dll），侧车在关窗收尾里优雅退出。装完未重启时版本
  行会同时显示“已安装”和“当前界面仍在用”。
- **数据与动作**：三组数据同屏异步加载；权限项优化 / 恢复、依赖引导、WebView2 更新 / 重启
  仍走原 RPC。成功后静默刷新对应分组，失败才弹错误；总览与定位计数随加载刷新。
- 行为锁：`tests/test_sidecar_optional_deps.py`（条目形状 / 状态枚举 / 白名单目标 /
  字体项不经后端返回）；`tests/test_shell_webview2_runtime_update.py`（运行环境分组、
  固定下载源、验签先于执行、启动体检不纳入）；RPC 白名单三方一致性由
  `tests/test_rpc_allowlist.py` 锁。

## 调试数据占用子页（设置页）

设置页「调试文件夹」工具格打开 `#tool-sheet` 的数据占用子页：左主栏「目录明细」沿用
`.space-row`（色点 + 目录名 + 说明 + 大小），右栏「总览」是环形图 + 根目录 + 提示，
操作卡放「打开文件夹」。目录配色变量定义在 `#tool-sheet[data-page="usage"]` 上，
饼图扇区与行内色点同源。数据来自 `get_data_usage`；打开文件夹走 `open_user_data_folder`，
成功后关闭子页。预热面改为打开子页后等目录明细落地再关。

## 关于页彩蛋（「开发中」标签掉落 + 员工守则）

- **入口只有一处**：关于页 hero 的「开发中」标签（`#about-dev-tag`）。标题栏版本号不挂任何
  彩蛋——它是全局可见的，动它等于让每次切页都可能抖一下版本号。
- **掉落文字**：连点该标签触发物理掉落（`app.js` `spawnFallingText`）。每第 5 次
  混入怪谈短语池 `FALLING_EGG_TEXTS`（红字变体 `.falling-text--egg`），其余掉标签自身的文字。
- **标签乱码**：每次切页掷 1% 概率（`EGG_TAG_GLITCH_P`，reduced-motion 跳过），命中时标签
  套一次乱码解码（`glitchDevTag` → 与第 10 条同款 `scrambleNumber`）——大部分时间它只是「开发中」。
- **员工守则**：连点 10 次（2s 内）弹出。结构 = 池 12 条每次抽 8（编号 1-8）+ 第 9 条固定
  （修订声明，给抽样一个"官方解释"）+ 第 10 条幽灵行——**每次打开条目不同**。条目逐条
  渐现（内联 animation-delay，reduced-motion 退化直显）；标题字距呼吸
  （`.maarm-modal-title--egg`）；守则列表滚动条隐藏（滚动保留）。文案锚点全部取 GUI 真实
  元素，数字母题（清点/数错）贯穿首尾。
- **第 10 条幽灵行**：数字「10.」与正文默认整行隐形；悬停时数字乱码解码落定
  （`scrambleNumber`，40ms×20 帧自左向右锁定；DecryptedText 手法自实现）+ 正文显影，
  移出复隐。
- **离开按钮 DodgeField [v6]**：躲避场 = 整张弹层卡，按钮二维逃跑（`app.js` `wireEggDodge`：
  接近 120px 触发、强度随距离平方衰减、位移上限 140px、出界钳制卡内 12px、撞墙滑移 +
  角落反困死——残余压力转墙向滑移选离光标最远候选）。**抓到 = 亮下一句**
  （`EGG_CATCH_LINES` 六句），末句亮起后放弃躲避，再抓一次才关门；点空白不关
  （`openModal` `closeOnOverlay: false`），Esc 仍可。灵感来自 reactbits.dev 的
  DodgeField / DecryptedText（MIT + Commons Clause）——未复制其代码，按公开交互行为
  vanilla 自实现；reduced-motion / 触屏不启用；监听经返回的 cleanup 随弹层关闭解绑。
- **关闭回响**：`openModal` 新增可选 `onClose`（按钮/点空白/Esc 三条关闭路径都触发、
  仅一次）；守则关闭后状态栏绿点连闪两下（呼应第 5 条"如果你看到它闪了两下"）。

## 成就提示条与成就管理页（`js/achievement-toast.js` / `js/achievement.js`）

**提示条**只消费壳侧推送 `{ type: 'achievement', data }`，载荷自足——`title` / `description` / `tier` / `hint` / `unlocked_ts` 都在里面，不回查 `get_achievements`（解锁瞬间的查询会与推送竞争）。形态是圆点入场 → 胶囊 → 详情卡，多条堆叠、队首 5 秒串行推进，点空白处或闲置 9 秒收回。四档视觉由 `data-tier` 驱动（`normal` / `rare` / `precious` / `hidden`），第四档的彩色环与彩虹标题复用页首的 `.maarm-text-scan--rave`；隐藏档解锁时额外放礼花，`prefers-reduced-motion` 下不放。

**管理页**是 `#ach-sheet` 子页，入口在设置页快捷工具（`data-tool="achievements"`）。它占据标题栏之下、底栏之上（顶栏与底栏常驻，窗口按钮与拖动区照旧），页头是返回 + 面包屑，筛选贴最右（页头不再单设关闭按钮，返回与 Esc 同效），正文按「左分组拉伸 / 右栏固定 340px」排，两列各自滚动（右列内容超出时在自己的列内滚，不带着左列走），进场动效与工具子页共用 `js/tool-sheet.js` 的 `sheetMotion`（两列卡片位移 + 淡入、左上优先，不写 `filter: blur`）：左边每组一张通用卡（卡头是组名与同组进度），右边是总览、解锁提示开关、备份与重置。打开时焦点移进层内并接管 Tab/Shift+Tab 焦点环（层下面是被覆盖的设置页，不拦就会把焦点送出去；有弹窗时让弹窗自己管）。右栏设 `min-width: 0`，操作结果（如导出路径）只占一行省略、完整路径进 `title`——否则一串绝对路径会把右栏顶宽、把左边挤窄。数据只来自 `get_achievements`（隐藏项后端已遮蔽标题/描述/提示与 `agg` / `target` / `progress`，锁定态不画进度条）与 `get_initial_state`（只取模块显示名），卡片三态是已解锁日期 / 进度条 / 隐藏遮蔽。只读态（`state === 'frozen'`）显示警示条并把进度写成「进度暂不可用」、导入与重置置灰——不把 0/1 画出来当真实进度；`frozen_reason === 'corrupt'` 是损坏且无法留备份（原文件未动），其余按版本过高说明。`repaired_backup` 非空时用同一条警示条告知「已自动修复，原文件备份为 X」，页面保持可读写。

**卡片动效**：照 reactbits TiltedCard 的写法重做——倾斜、按下、翻面走同一条二阶弹簧（`v += (ω²(target−x) − 2ζω·v)·h`，240Hz 子步防大 dt 失稳），参数同它的默认值：tilt ω=20·0.2^smoothness、ζ=1−0.3·smoothness（0.6 → 7.62 / 0.82），翻面 ω=9.5、ζ=0.72（略欠阻尼，到位回弹约 6°），按下 ω=26、ζ=0.8；放大与抬升单走一组更快的弹簧（ω=24、ζ=0.9，约 0.24 秒到位），悬停立刻有回应，不拖着等倾斜。角度全部由 js 逐帧写进 CSS 变量，样式里不设 transform transition——CSS 缓动会和弹簧叠成二次延迟。静止后移出动画队列，不空转。扫光仍由指针即时驱动（不参与弹簧），`prefers-reduced-motion` 下倾斜目标恒为 0、翻面走临界阻尼。未解锁的卡不倾斜也不放大（只有按下回弹），不做 `will-change` 提层——提层会让文字从次像素抗锯齿退化成灰度。

**翻面看触发条件**：每张卡是 `role=button` + `tabindex=0`，点一下（或 Enter/空格）翻到背面看 `hint`，同屏只翻一张；Esc 先收背面、再按一次才离开，点正文空白也收。翻的是卡本身（`--flip` 并进同一个 rotateY）；卡只做三维舞台，底/描边/裁切都在两个面上，这样框和内容一起转、扫光也被圆角裁住。背面同样接倾斜与扫光（卡整体绕中心转）；面绕 Y 转了 180°，本地 x 与观感左右相反，所以扫光位置与光带角度按镜像折算。隐藏项未解锁时后端已把 `hint` 抹空，背面写「？？？」；卡高不变——背面是绝对定位的整卡覆盖层。

**右键重放解锁提示**：在已解锁的卡上右键，把该条目的视图数据直接交给提示条 `push()`，重放解锁动画（隐藏档连礼花一起），便于调试与重温；纯前端回放，不发 RPC、不写盘，进度与存档不受影响。未解锁的卡无可回放的解锁瞬间，右键静默；拖动后的松手不算点击，右键同理。

**层级**：成就页 9000 < `#ach-fx`（礼花画布，全窗、`pointer-events: none`）9400 < `#ach-island` 9500 < 模态 9999。解锁提示是全局通知，必须压在成就页之上——成就页打开时解锁的东西不能看不见；岛底距 100px，避开 `#error-toast` 的 56px。

**文案安全**：标题、描述、触发条件都来自插件 catalog（不可信输入），一律写 `textContent`；`innerHTML` 只用于静态骨架与本仓库 `MaaRMIcons.svg()` 的静态串。徽标图标 `trophy` / `lock` 在 `icons.js` 的 LUCIDE 分区。

## 冒烟验证

无构建链也能验证：仓库根起临时 HTTP 服务指向本目录，浏览器打开
（app.js 通信层会因无 WebView2 桥报预期错误，不影响图标层验证）；
或在 node 里 `global.window={}; require('./icons.js')` 后逐个
`MaaRMIcons.svg(name)` 渲染检查。

样式与动效（纯 CSS 部分）可用无头 Edge 定格取帧，不必靠截图撞运气：

```powershell
msedge.exe --headless=new --screenshot=out.png --window-size=900,240 "file:///…/probe.html"
```

- **钉住动画相位**：元素写 `animation-play-state: paused` + `animation-delay: -Xs`
  （多条动画用逗号对齐顺序，如 `-3s, -2s` 分别钉光束与色相），页面一加载就停在该相位。
- **量化颜色**：把同一套类与变量铺成实心条带（`background-clip: border-box` 覆盖），
  逐列做 sRGB→OKLab 换算后统计感知亮度极差／彩度均值，用数字判断「明度是否真的平」，
  比目视可靠。
- **查语法与特性支持**：`--dump-dom` 跑一个用 `CSS.supports()` 逐条打印结果的页面，
  拿到的是当前引擎的真实判定（比猜版本号可靠）。

### 驱动真实 app.js 的桥桩探针（渲染路径验收）

`app.js` 启动即访问 `window.chrome.webview`，直接开 `index.html` 会因无桥而中断。要验证
「远程数据在**真实渲染路径**下的表现」（公告/更新卡是否只出纯文本、按钮发出的调用形态），
用一份**临时副本**：复制 `index.html`，在 `<body>` 后插桥桩、在 `</body>` 前插判据脚本。

- **桥桩**：`window.chrome = { webview: { addEventListener, postMessage } }`；`postMessage`
  里按 `msg.method` 回包（`fetch_announcement` / `check_update` 喂构造好的 payload）。
  回包必须 `setTimeout(..., 0)` **异步**派发——同步派发会让 app.js 的初始化在同一次调用里重入。
- **判据**：点 `[data-tab="about"]` 切页、点卡片按钮，然后把桥桩记录的调用
  （`window.__calls`）、两个卡片的 `innerHTML`、以及 `window.__xss` 有没有被
  `onerror`/`onload` 置位，写进 `<pre id="probe-out">`。
- **取回**：`--dump-dom` 抓判据，`--screenshot` 看版式（两条命令同上面的无头 Edge 用法）。
  ⚠️ `--screenshot=` 要给 **Windows 路径**：Edge 不认 Git Bash 的 `/tmp/...`。
- **读法**：payload 在卡片 `innerHTML` 里应呈现为 `&lt;img …&gt;`（转义文本）、`__xss`
  保持 undefined、外链调用只有 `open_external_url {"target":"…"}` 形态。

探针是临时验证产物，**用完即移出仓库**（见 [`AGENTS.md`](../../../AGENTS.md) 作业纪律 2）。

四种关键场景已经固化成自动化验收：正常启动、后端不回包、迟到弹窗、慢看板。
它复制页面到临时目录、注入桥桩，用本机 Edge/Chrome（或 CI runner 自带的 Chrome）
跑无头浏览器并断言结果，见
[`tests/test_frontend_bridge_acceptance.py`](../../../tests/test_frontend_bridge_acceptance.py)。
