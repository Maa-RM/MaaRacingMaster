# motorcade（车队经营）域内 Code Wiki

> **本文是什么**：车队经营收菜模块的域内知识——图结构、判据来源、真机调参去哪改。
> **本文不是什么**：不是游戏规则事实（[RULES.md](RULES.md)）、不是 MaaFW 协议（[MAAFW_GUIDE.md](../../../docs/MAAFW_GUIDE.md)）、不是桥实现（[core/CODE_WIKI.md](../../core/CODE_WIKI.md) §1.10）。
> **信源等级**：L2 —— 图结构以 `resources/pipeline/motorcade.json` 的 `attach._label` 为准，本文只做导航。

## 模块形态

单 dwell 收敛图 + 薄壳宿主，收菜就地停在地图交棒给可选的第二段「商店购买」：

- `module.py`：装配插件图与启动链 bundle（`startup.anchor.hall_race` 是 `motorcade.点返回` 的终点，按引用取自启动链）→ 单次 `run("motorcade.boot", reached="motorcade.__exit.经营地图", deadline_s=900)`。收菜正常出口是地图主界面的 `__exit`（认顶部标题，挂在「完赛探针 → 金pin门」之后——赛事全绿、人才也处理完才是任务走完），**不再先退大厅再进图**：开关开时直接交给商店段（`shop_flow.ShopBuyer`，买完自己退大厅），关时由本模块调 `return_to_hall` 退大厅。商店段故障只降级为 WARNING，用户停止仍如实返回 `False`；`stop` 双通道（lifecycle + graph.request_stop），`cleanup` 销毁框架。
- 配置面（`CONFIG_UI` v2）：`auto_buy_parts`（开关，默认关）与 `buy_scope`（只史诗 / 史诗+高级 / 全品质，`visible_if` 开关）；摘要只在开关打开时给「配件购买：<范围>」。开关关着时全链路与改造前逐字一致。
- `resources/pipeline/motorcade.json`：节点清单以该文件为真源（数量不抄进文档）。boot 每 ~600ms 按序轮询；**页面门**（地图门 / 造访门 / 替换门，均 DoNothing 路由器）把动作按屏分组，防面板态串屏误命中（面板上槽位白块可达 1592~2842px，裸窗口全过 400 阈值）。
- 商店段节点统一是 `_module_driven` 单发节点（`motorcade._shop.*`，`_anchor_only` 无路由），由 `shop_flow.py` 一步一步驱动；`点经营` 另有单发版 `motorcade._shop.点经营`——原节点带 next 通往收菜链，直接跑会跑进 boot 轮询表。入口先探测「交易中心」铭牌：命中说明收菜已就地交棒、人在地图，直接往交易中心走；探不到才回退大厅入口。
- 扫卡识别与过滤在 `shop.py`（纯函数，吃一帧 + 文字块）；屏幕事实（货架区、边缘阈值、卡宽卡距、关键词、弹窗四块 ROI）在 `resources/calibration/shop_scan.json`，加载时自检坐标与必需字段。

## 业务卡与日志组

一次运行一张「车队经营」卡，覆盖收菜、可选商店与退场；`start()` 在 `finally` 按实况显式提交终态。主动停止记 `incomplete` 并用 INFO 交代，核心失败 `failure`，正常完成 `success`，退场未确认或商店范围未确认 `warning`。商店段不再单独开卡，收口原因由 `shop_flow.ShopBuyer.last_outcome` / `range_confirmed` / `last_leave_ok` 提供。组协议见 [core CODE_WIKI §1.5.2](../../core/CODE_WIKI.md#152-组协议结构化日志adr-0007)。

## 六层动作（boot.next 优先级即步序）

1. **清场**：奖励弹窗（晋升标题模板）→ 驱赶弹窗（advance）→ 点关闭弹窗
2. **地图门下**：三槽收取（`MaaRM_ColorMatch` 白块 ≥400，点框中心 = 全领）→ 完赛探针（亮绿 ≥1200 全绿跳派遣）→ 一键派遣 → 确认派遣
3. **人才门下**：金 pin 门控（pin 在 = 今日尚未访问人才中心，开面板即清除——RULES §4.6）→ 造访门 → 升级箭头门（候选卡评分行右端绿色双箭头在 = 值得换 → 点签约 → 替换门 → 点第一张替换 → 确认签约；不在 = 点下一个推进候选，末位候选该钮变暂不签约 → 刷新弹窗）——**判定在造访面板做，不靠“进替换面板再退回来”**；下一个 = `s_recruit_driver` 服务器消费（源码实证）。替换面板内另有一条退路：点第一张替换认不出时只按左上返回键退回造访面板再推进候选（该屏左上返回键与主页键同框同分，不退路会卡死，退路也不得把主页键放进模板集）
4. **刷新弹窗**（「刷新并查看下一批」单块短语）：只判不点（消费类），→ 点返回
5. **出口**：点返回（只认返回箭头 `startup.spec.back`，退一级）→ `startup.anchor.hall_race` 终点；回主页（`startup.spec.home`）是汇聚表末位的退路，只在别的候选全落空时出手——它一跳就回大厅、本轮收菜随即结束，所以不参与面板内推进。点经营（大厅 OCR）同样在 boot 表末段。大厅判据是「比赛按钮 **且** 底栏」两条件同帧成立；展示态（车展动画，底栏消失）由本图自己的 `motorcade.大厅待机` 支点空白唤醒后回汇聚表继续——它同样取两条件「比赛按钮 **且** 广告卡「了解更多」」，有正证据才点空白，**不能引用启动链的 `startup.hall.idle`**，它点完通到确认链终点，任务会在「还没干活」时结束

## 调参去哪

| 要改什么 | 去哪 |
|---|---|
| 某节点识别窗口 / 阈值 / HSV 区间 | `resources/pipeline/motorcade.json` 对应节点（改后跑 `tools/pipeline/truth.py`） |
| 升级箭头模板 | `resources/image/motorcade_visit_upgrade_arrow.png`（31×30，从真机 1280×720 帧 1:1 裁，含箭头本体与外描边、四角带 2px 卡底色；rgb 实测：有箭头 1.000（来源帧自身）/ 同卡位灰色锁图标 0.527 / 其它屏 ≤0.36，节点 `threshold` 取自这两档之间，取值见 `motorcade.json`）。**不可换尺寸或换卡位复用**：替换面板的左卡把同一箭头画到约 14px 宽，同模板只有 0.30，那里要另裁一组 |
| 颜色区间标定方法 | 真机帧取色定 HSV 区间后写进对应节点的 `lower/upper`（`method: 40` = HSV、`connected: true` 只数最大连通块、`count` 为下限）；改完跑 `tests/test_nav_colormatch.py` 锁住语义 |
| 前置等待 / 超时 | 节点 `pre_delay/post_delay/timeout/wait_after_ms`（口径：语义承重字段逐节点显式，纯协议默认可省） |
| 总时限 | `module.py` `RUN_DEADLINE_S` |
| 游戏规则事实 | [RULES.md](RULES.md)（外部事实，改动须人工复核） |

## 历史约束（已否决路线，别再走）

- **不回 `core` 注入插件私有识别桥。** 现役桥白名单与参数契约由 `core/bridge_contract.py`、`tests/test_bridge_contract.py` 与 ADR-0030 锁定；商店的扫卡 / 过滤 / 排序状态机留在插件 Python。
- **不用白条或绝对亮度阈值做主定位。** 整帧压暗后这类判据整体失效；卡片定位用局部对比的竖边（相对判据），白条只留作格数校验。
- **不按货架价格排序，也不用货架价格预判买得起。** 折扣现价与划线原价会粘连、压暗后会读错十倍；买得起与否只认购买弹窗的「消耗」。
- **不主动滚动补第三行。** 经营商店固定 10 格，第三行在排除范围内；截断行只报「未读全」，不参与可买判断。

## 真机验证清单

MaaRM_ColorMatch 桥三处首用（收取白块 / 完赛探针 / 金 pin）；刷新弹窗必现性摘帽（现单样本）；升级箭头判据的真机正向命中（现有素材只有「有箭头」与「同卡位锁图标」各一帧，且正样本是模板来源帧自身，换一批候选需重新确认分数）；末位候选点暂不签约后的面板形态（自动弹刷新弹窗 vs 空造访面板）。异常样本回填节点参数后重跑。
