# ADR-0032（arch-shell）：宿主生命周期组按家务行承载

- **状态**：`accepted`
- **日期**：2026-12-05
- **决策者**：用户（按 MAA 生态日志规律拍板）· AI 落实施
- **相关**：[ADR-0024](0024-arch-shell-日志面板读侧叙事视图.md)（叙事组卡与渲染门槛）· [ADR-0017](0017-arch-shell-无组散行收进其他日志容器卡.md)（容器承载）· [ADR-0007](0007-contract-log-日志记录为唯一事实源双投影.md)（组事件协议）

## 背景

控制器按队列任务逐个开「运行启动」「运行收尾」生命周期组。前端把它们当业务组卡渲染，于是一次含两个任务的运行会出现两对宿主卡片。MAA 生态的通行规律是按任务链分节、成功静默、失败/告警必显，启动与收尾属于任务之间的家务，不单独占卡（对照结论见 [ADR-0024](0024-arch-shell-日志面板读侧叙事视图.md) 背景）。

## 决策

1. 控制器生命周期组使用机器枚举 `kind=lifecycle`，与业务组（`session` / `phase` / `loop` / `step`）区分。
2. 前端不为 `lifecycle` 组建卡，也不让它打断「其他日志」的散行序列；组内行按容器渲染门槛处理：纯 INFO 静默，WARNING/ERROR 进入「其他日志」，ERROR 自动展开。
3. `lifecycle` 组仍保留组事件、组号与文件投影，复制文本照常包含 `GROUP-START` / `GROUP-END`——隐藏只发生在面板渲染层，事实源不变。
4. 不新增前端按标题或文本特判的路径：区分只读协议字段 `kind`。

## 后果

**收益**：正常运行时面板只保留业务卡；宿主启动/收尾家务在成功路径消失，异常时以「其他日志」出现并可展开，和 MAA 生态的策展口径一致。

**代价与约束**：

- 不能给 `lifecycle` 组挂状态徽章，也不能指望卡头承载它的进度。
- 不能靠它推导一次运行的起止；运行身份仍由任务列表与业务卡表达。
- 新增宿主家务日志若需要常驻可见，仍走生产侧站点与级别，不靠本组绕开渲染门槛。

## 证据

- 实现：[`core/controller.py`](../../maaracing_master/core/controller.py) 的 `_run_group` · [`js/log.js`](../../apps/MaaRacingMaster.Shell/frontend/js/log.js) 的 `renderEvents`。
- 回归：[`tests/test_controller_run_groups.py`](../../tests/test_controller_run_groups.py) 断言生命周期组 `kind=lifecycle`、组内错误仍归组并以 failure 收尾。
