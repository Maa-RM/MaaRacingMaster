# motorcade（车队经营）域内 Code Wiki

> **本文是什么**：车队经营收菜模块的域内知识——图结构、判据来源、真机调参去哪改。
> **本文不是什么**：不是游戏规则事实（[RULES.md](RULES.md)）、不是 MaaFW 协议（[MAAFW_GUIDE.md](../../../docs/MAAFW_GUIDE.md)）、不是桥实现（[core/CODE_WIKI.md](../../core/CODE_WIKI.md) §1.10）。
> **信源等级**：L2 —— 图结构以 `resources/pipeline/motorcade.json` 的 `attach._label` 为准，本文只做导航。

## 模块形态

单 dwell 收敛图 + 薄壳宿主（无状态机、无流程分支）：

- `module.py`：装配插件图与启动链 bundle（`startup.anchor.hall_race` 是 `motorcade.点返回` 的终点，按引用取自启动链）→ 单次 `run("motorcade.boot", reached="startup.anchor.hall_race", deadline_s=900)`；`stop` 双通道（lifecycle + graph.request_stop），`cleanup` 销毁框架。
- 任务卡形态：零配置、无阶段——单 dwell 图没有可线性插入的起点，`STAGE_ORDER` 留空（GUI 不显示断点列表、也不接受断点起点）；摘要是「可选项的快速提示」，无选项即不返回摘要。封面 `resources/cover.jpg` 由模块声明、`core/covers.py` 解析下发。
- `resources/pipeline/motorcade.json`：节点清单以该文件为真源（数量不抄进文档）。boot 每 ~600ms 按序轮询；**页面门**（地图门 / 造访门 / 替换门，均 DoNothing 路由器）把动作按屏分组，防面板态串屏误命中（面板上槽位白块可达 1592~2842px，裸窗口全过 400 阈值）。

## 六层动作（boot.next 优先级即步序）

1. **清场**：奖励弹窗（晋升标题模板）→ 驱赶弹窗（advance）→ 点关闭弹窗
2. **地图门下**：三槽收取（`MaaRM_ColorMatch` 白块 ≥400，点框中心 = 全领）→ 完赛探针（亮绿 ≥1200 全绿跳派遣）→ 一键派遣 → 确认派遣
3. **人才门下**：金 pin 门控（pin 在 = 今日尚未访问人才中心，开面板即清除——RULES §4.6）→ 造访门 → 点签约 → 替换门 → 绿绶带probe（hit → 替换第一张 → 确认签约；miss → 点返回替换 → 下一个/暂不签约）——**每个候选都进替换面板，两条路都消费候选，无乒乓**（源码实证：下一个 = `s_recruit_driver` 服务器消费，替换面板返回键只 destroy）
4. **刷新弹窗**（「刷新并查看下一批」单块短语）：只判不点（消费类），→ 点返回
5. **出口**：点返回（全局 home/back 模板，兼搁浅屏兜底）→ `startup.anchor.hall_race` 终点；点经营（大厅 OCR）在 boot 表末位

## 调参去哪

| 要改什么 | 去哪 |
|---|---|
| 某节点识别窗口 / 阈值 / HSV 区间 | `resources/pipeline/motorcade.json` 对应节点（改后跑 `tools/pipeline/truth.py`） |
| 颜色区间标定方法 | `docs/plan/` 车队经营 plan 证据节（视频帧 HSV 标定口径）；改完同步 `test_nav_colormatch` 语义不受影响 |
| 前置等待 / 超时 | 节点 `pre_delay/post_delay/timeout/wait_after_ms`（口径：语义承重字段逐节点显式，纯协议默认可省） |
| 总时限 | `module.py` `RUN_DEADLINE_S` |
| 游戏规则事实 | [RULES.md](RULES.md)（外部事实，改动须人工复核） |

## 真机验证清单（A1~A3 待跑）

MaaRM_ColorMatch 桥四处首用；刷新弹窗必现性摘帽（现单样本）；替换链 miss 路径推进（点返回替换 → 下一个，视频未覆盖后退）；末位候选签约后的面板形态（自动弹刷新弹窗 vs 空造访面板）。异常样本回填节点参数后重跑。
