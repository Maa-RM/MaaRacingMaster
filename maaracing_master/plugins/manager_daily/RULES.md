# 车队经理模式 · 游戏规则事实（竞技场）

> **性质**：外部事实，**不是**本仓库的设计选择。改这里等同于改「游戏是怎么运转的」，
> 必须有人复核（真机/客户端 Lua）后再落笔，不能凭实现需要倒推。
> **适用范围**：车队经理模式 → 比赛 → 竞技场（高手竞技场）。赛季会换名，页面判据不认联赛名。

## 挑战次数

- 竞技场每天免费 **6 次**（`common/data/manager_play_jjc_dat.lua` 的 `ChallengeTimesFree = 6`）。
- 界面文案是**余量**口径：`今日免费挑战次数:X/6`，`X` = 今天还剩几次，今日已挑战 = `6 − X`。
- 免费次数用完后文案切成 `今日付费挑战次数:X/4`，`X` 是**付费存量**（不是已用）。看到这条文案即停，不点付费挑战。

## 选对手弹窗

- 固定三行候选，每行：排名数字、车手名、段位分、总战力、右侧红「挑战」按钮。
- **总战力数字的着色 = 与该玩家自己阵容总战力的比较**：绿色表示**不高于**我方，红色表示高于我方。
  客户端原文（`ui/panel/manager/arena/component/uicom_manager_arena_pick_opponent_item.lua`）：
  `self.CompCombatPower:updateView(combatPower, carGroupList, combatPower > myTotalCombatPower and "red" or "green")`，
  其中 `myTotalCombatPower = managerMgr:getMyTotalCombatPowerByArena()`。
  2026-12-11 四份真机列表实测吻合：我方 42574 时 29700 / 29717 为绿、其余全红；绿行 1653~1720 个
  饱和绿像素、红行为 0，无中间态。
- 因为判据是 `>`，**同战力显示绿色**；着色随我方阵容变化，不是对手的固有属性。
- **着色只说明纸面强弱，不等于胜负**：同一天实测赢过 53323（我方 42574，高出 25%），
  也输给 51139（高出 20%）。不要在着色/战力上做「高过我就必输」的判据。
- 右上角 `免费刷新:X/N`：每日免费次数来自 `arenaChallengeConfig.RefreshTimesFree`（界面显示 6 次），
  `X = 免费次数 − 今日已刷新次数`（`manager_mgr_arena_extend.lua:getArenaRefreshStatus`）。
  免费次数用完后按钮换一个本地化键、显示的是**付费存量**，点击会先弹「消耗钻石刷新」确认框。
  免费/付费共用 `TodayRefreshTimes` 一个计数。
- 弹窗右下同时显示 `今日免费挑战次数:X/6`，与竞技场主页同口径（余量）。

## 比赛段

- 竞技场强制自动技能，HUD 只有速度档（`»x1 / x2 / x3`）与暂停；不点自动按钮。
- 开场动画右上「跳过」`x≈0.917~0.949 / y≈0.079~0.117`，只在开场存在。
- **「暂避锋芒」**：己方积分已无法反超、赛果已锁定时，比赛中途弹出模态框——
  标题「暂避锋芒」，正文「己方积分已无法再超越对方，赛果已锁定。是否暂避锋芒，提前结算比赛？」，
  下方「继续比赛」`0.355~0.446 / 0.772~0.828` 与「结算比赛」`0.551~0.641 / 0.772~0.828`（2026-12-11 实测）。
  - 框是**模态的**：不点就一直冻结（实测画面逐像素静止 21s，直到人工点击才继续）。
  - 赛果已锁定，点「结算比赛」与等比赛跑完结果相同，但能省掉剩余赛程。
  - 它出现即等价于「本场已输」，可作为失败信号；弹窗带「记住选择」勾选，勾了以后不再弹。

## 结算

- 两段：段位页右下「下一步」→ 结果页右下「退出」→ 回竞技场主页或选对手弹窗。
- 胜/负是**同一套按钮**：结果页横幅写「胜利」或「失败」，其余流程一致（横幅下方提示「点击界面继续」）。

## 客户端证据

> 反编译客户端 `module/mgr/...`、`ui/panel/manager/...` 下的文件路径均相对客户端源码根，仓库内不落绝对路径。

- 判色：`ui/panel/manager/arena/component/uicom_manager_arena_pick_opponent_item.lua`（`combatPower > myTotalCombatPower and "red" or "green"`）。
- 免费次数与刷新状态：`module/mgr/manager/manager_mgr_arena_extend.lua` 的 `getArenaRefreshStatus`；配置项 `arenaChallengeConfig.RefreshTimesFree`。
- 主面板与刷新按钮：`ui/panel/manager/arena/panel_manager_arena_pop_pick_opponent.lua`（`updateRefreshButton` / `onRefreshClicked`，付费前有确认框 `T_Manager_Arena_Refresh_Pay_Diamond`）。
- 「暂避锋芒」文案属本地化数据，未在 Lua 源码里以明文出现；其界面事实以真机帧为准（见下表）。

## 已知盲点：逐层返回键是盲坐标（**已决定接受**）

- **现状**：`manager_daily.json` 的 `manager_daily.返回` 用 `MaaRM_Input` 点 `[0.03, 0.04]`，
  `recognition` 是 `DirectHit`——不看画面、直接点左上返回键，靠「竞技场主页 / 比赛主选择都能
  用同一个返回键退出」这条界面事实逐层退到经理大厅（直到「车手模式」出现为止）。
- **为什么不收敛到 `startup.spec.back`**：本模块只挂自己的 `PIPELINE_DIR`，没挂启动链
  （`graph.add_plugin(STARTUP_PIPELINE, STARTUP_IMAGE_DIR)`），拿不到那条「只判不点」的返回键
  识别规格；要收敛就得先挂启动链，等于把启动链全部节点与图片并进本模块的图，扩大加载面与
  探针耗时。2026-12-14 决定**维持现状**。
- **这是一个已记录的风险，不是遗漏**：盲坐标的真机依据是 2026-11 起的左上返回键位置稳定；
  改坐标或改用识别都要重新评估并重录真机。真要根治，路径同样是「挂启动链 + 改用
  `startup.spec.back`」，届时需重跑本模块全量导航用例。

## 复核记录

| 日期 | 依据 | 结论 |
|---|---|---|
| 2026-12-11 | 真机调试帧（1280×720，车队经理日常 4 场） | 着色口径、免费刷新 6 次、「暂避锋芒」模态与坐标、胜负共用结算流程 |
| 2026-12-11 | 客户端 Lua（对手行组件 + arena 管理器） | 判色条件为 `>` 我方竞技场总战力（同战力算绿）；免费/付费刷新共用一个今日计数 |
