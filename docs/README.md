# docs — 文档索引与写作规范

## 文档目录

| 文档 | 职责 |
|---|---|
| [`AGENTS.md`](../AGENTS.md) | AI 协作守则、核心架构不变量与知识路由 |
| [`CONTRIBUTING.md`](../CONTRIBUTING.md) | 贡献指南、开发流程与 PR 验收标准 |
| [`MAAFW_GUIDE.md`](./MAAFW_GUIDE.md) | MaaFramework 能力签名、Pipeline 协议、选型/分工判据与实测坑 |
| [`RELEASE.md`](./RELEASE.md) | 分支模型、PR 准入、commit 粒度与发版流程 |
| [`SELF_CHECK.md`](./SELF_CHECK.md) | 环境与启动的分步验收清单 |
| [`announcement.md`](./announcement.md) | 公告通知卡格式规范 |
| [`latest_release.json`](./latest_release.json) | 版本标记投放数据（字段口径见 `core/remote_meta.py`） |
| [`update_log.md`](./update_log.md) | 面向玩家的更新说明（Release 正文由此抽取） |

子系统与专项说明各归其主：`apps/MaaRacingMaster.Shell/README.md`、`apps/MaaRacingMaster.Shell/frontend/README.md`、`maaracing_master/core/resources/startup/README.md`、`maaracing_master/plugins/<id>/RULES.md`、`tools/pipeline/README.md`、`tools/experiments/README.md`。实现细节与局部避坑直接写在对应源码 docstring / 注释与节点 JSON `attach._label` 中，不再维护独立百科。

**按改动目的找起点**（细节在各自真源，这里只给落点）：

- **动一个插件**（页面识别与连线、动作、配置面板、卡片文案）→ [`templates/plugin/README.md`](../templates/plugin/README.md) 起步；业务判据先读 `plugins/<id>/RULES.md`。
- **动宿主边界**（输入注入、队列、日志组协议、调试作用域）→ [`AGENTS.md`](../AGENTS.md) 的知识路由与 [`MAAFW_GUIDE.md`](./MAAFW_GUIDE.md)。
- **动发布与协作流程** → [`RELEASE.md`](./RELEASE.md) 与 [`CONTRIBUTING.md`](../CONTRIBUTING.md)。

## 文档写作规范

### 只写现状与避坑依据，不复制代码

- **不写代码镜像**：目录树、类索引、方法清单与源码转述一律由 grep 和源码 docstring 承担，不进文档。
- **不抄录可机检的真源数值**：凡能由 JSON / 代码算出的值（阶段数、计数、清单长度），正文只写指向真源的路径（机检 [`tests/test_doc_no_copied_numbers.py`](../tests/test_doc_no_copied_numbers.py)）。
- **写现状，不写过程**：回答「现在是什么、为什么不走另一种做法」，不写「第 N 轮改了什么、原来如何、评审怎么说」——变更史归 git commit 与 [`update_log.md`](./update_log.md)。
- **不回声**：读者自己看得到的输出、diff、原文不重复粘贴；删除后只带走「当初怎么讨论的」的文字直接删掉。
- **被否方案只留「为什么不通」**：并写进对应源码注释 / 子系统 `README.md`；跨文档只留指针，不复制真源。

### update_log 收录判据

[`update_log.md`](./update_log.md) 是**面向玩家的更新说明**（Release 正文信源），唯一读者是玩家。每条自问「玩家装上新版后能看到、感到什么不同」：

- **写**：新功能、界面与交互变化、行为变化、操作更跟手、启动更快、包更小、报错更清楚、新增可选开关。
- **不写**：内部重构与模块拆分、测试与 CI、文档与规则、实验与探针、内部接口、代码整洁、统计量与测量值本身。
- **不出现**：文件路径、类名 / 函数名、测试计数、commit 哈希、实验代号。
- **组织**：按「新增 / 改进 / 修复 / 移除」分组，每条一句话，用玩家语言；未发布改动不提前写入（发版时从 `git log <上个 tag>..HEAD` 提炼）；纯内部版本保留小节标题并写「本次为内部调整，玩家无可见变化」。

## plan 规范（`docs/plan/`）

`docs/plan/` 是**本地工作台**（gitignore 不入库）：临时方案、行为契约、对比草稿落这里，不作正式知识引用。

- **新建从模板起笔**：[`templates/plan/PLAN_TEMPLATE.md`](../templates/plan/PLAN_TEMPLATE.md)（较大改动配合 [`BEHAVIOR_CONTRACT_TEMPLATE.md`](../templates/plan/BEHAVIOR_CONTRACT_TEMPLATE.md)）。
- **头部护栏（机检 [`tools/check_repo_hygiene.py`](../tools/check_repo_hygiene.py) R6）**：必须填 `状态`（仅 `active` | `retiring`）、`归属去向`、`退役条件`（禁止占位符与「等后续再看」）；`retiring` 时必填含 PR 号或提交哈希的 `落地锚`。`更新` 可选，供台账算未动天数。
- **没有 `done` / `已完成` / `archived`**：plan 的完成不是状态，离开活树才是。不要求 100% 落地才退役，未完成项转成 issue（`label: self-todo`）或写明接手 plan 即可按下面四步退役。

### 退役四步（顺序不可换）

1. **结论迁 home**：成立结论写进源码 docstring / `RULES.md` / `MAAFW_GUIDE.md` / 子系统 `README.md` 或 issue，证据按 [`AGENTS.md`](../AGENTS.md) 红线 6 口径留痕，不写 plan 路径。
2. **资产提升或随删**：仍被消费的脚本/数据移入 `tools/` 或所属插件并改好引用；一次性脚本随 plan 移走。
3. **拔引用**：全仓确认正式文档与代码对本文零引用（`check_repo_hygiene.py` R3 验收）。
4. **转移**：移入 `docs/plan/_retired/`（保持原名，头部留 `retiring` 与 `落地锚`）。`_retired/` 仅作本机历史比对，不计台账、不被任何文档或代码引用。
