# 发版与提交纪律手册（RELEASE）

> **本文是什么**：本项目的分支模型、PR 准入、commit 粒度与 amend 边界，以及完整的发版流程（清理 → 定版本号 → 主题 PR 合入 → release 收口 → 打 tag → 触发 CI/CD）。适用于任何会写远端历史的操作：push 分支、push 稳定线、打 tag、开 / 合 PR、发布。
> **本文不是什么**：不是协作守则与知识路由（见 [AGENTS.md](../AGENTS.md)）；不是贡献者入门（见 [CONTRIBUTING.md](../CONTRIBUTING.md)）。
> **真源路由**：版本号 = git tag（`git tag --sort=-v:refname`）；版本标记 = [latest_release.json](./latest_release.json)；玩家更新说明 = [update_log.md](./update_log.md)；发布流水线 = [.github/workflows/release.yml](../.github/workflows/release.yml)；打包脚本 = `scripts/release/assemble.ps1`。
> **继承**：通用协作规则见 [AGENTS.md](../AGENTS.md)；本文只补充本对象特有约束，版本事实以 git tag 为准、不复制版本号。

当前发布模式：**单主干 + 短命主题分支**——一切工作从 `origin/master` 切出 `type/slug` 分支，一个主题收口即 squash 合入并删除该分支；`master` 历史保持线性，发版打 tag 触发 CI。

## 分支模型（单主干 + 短命主题分支）

- **稳定线**（默认分支 `master`）是唯一的长期分支，**历史线性**：只收**沉淀**——一个主题收口（实现 + 回归 + 验收齐了）才经 PR 合入，合并时 CI 自动全量测试——稳定线上每个点都可运行、可发布。稳定线受 **GitHub 规则集（`stable-master-pr-only`）保护**：直接 push 一律被远端拒绝，只允许 **squash 压扁合并**（每个主题恰好一个 commit），**任何人（含仓库所有者）不可绕过**：规则集 `bypass_actors` 为空（`current_user_can_bypass` 为 `never`），传统分支保护 `enforce_admins=false` 的豁免不覆盖规则集，因此 `--admin` 也会被规则集拒绝。
- **必需检查双登记迁移陷阱**：`stable-master-pr-only` 规则集与传统分支保护同时登记了必需检查（如 `单元测试 (pytest) (3.11)`），且「合入前分支须最新」由传统分支保护的 `strict=true` 承载（规则集侧为 `strict=false`）。后续若退役传统分支保护，必须先确认规则集侧已持有全部必需检查并同步开启严格最新要求，否则会静默丢失 CI 门禁与最新性校验。
- **主题分支**：一切工作从 `origin/master` 切出，**一个主题一条，收口即合入、合入即删**（仓库开着 `delete_branch_on_merge`）。**分支是脚手架，不是档案**——跨周工作按**可交付里程碑**拆成多条分支，每条都能独立合入并保持 master 可运行。
- **命名规范**（[Conventional Branch](https://conventional-branch.github.io/)，CI 硬拦）：

  | 类型 | 用途 | 示例 |
  | --- | --- | --- |
  | `feat/<slug>` | 新功能 / 新能力 | `feat/branch-conventions` |
  | `fix/<slug>` | Bug 修复 | `fix/settlement-rounding` |
  | `chore/<slug>` | 文档、CI、依赖、治理、杂务 | `chore/repo-branch-model` |
  | `hotfix/<slug>` | 线上紧急修复（从 tag 或 master 切） | `hotfix/launcher-crash` |
  | `release/<版本>` | 打 tag 前的最后收口 | `release/v0.32.2-dev.2` |

  slug 全小写、仅 `a-z0-9.-`，用连字符不用下划线，需说明用途的分段加在后缀（如 `chore/actions-bump-pkgtest`）。`dependabot/**` 为机器生成分支的豁免，不受此约束。
- **历史例外只留一条**：以 `archive` 为前缀归档的旧草稿线分支（存放旧走法的 `dev-d542Bb` 线）永久保留，作用是让旧草稿线的提交在远端仍可解析（证据锚、历史比对要用）。它**只读**：不新增、不写入、不当合并源；新的长历史一律不再产生。
- **一个主题一份独立工作区**：并行工作时每个主题用独立工作区（`git worktree` 或独立 clone 均可），HEAD 只停在自己的主题分支；共享检出不切到 `master`、不改史、不丢别人未提交内容。解释器与验证入口用仓库声明的环境（见 [CONTRIBUTING](../CONTRIBUTING.md)），环境放在哪个目录属个人配置。
- 发版顺序随之固定：**功能 / 修复按主题各开 PR 合入稳定线 → release 分支只含版本日志与版本标记、单独开 PR 合入 → tag 打在该 release 提交上**（见使用流程 ③→④→⑤）。tag 必须打在稳定线含全部改动的那份上，不落在功能主题提交上。

## PR 准入（开 PR 前自检）

- **命名**：`type/slug`（见上表）。CI 硬拦不合规的头分支；`dependabot/**` 豁免。
- **体积**：只设软线、不做硬拦截——超软线（阈值与判定以 [`tools/pr_conventions.py`](../tools/pr_conventions.py) 为准）只在 PR 输出警告、要求在描述里写清为何不能拆，不阻断合入（硬门槛只会逼出碎 PR、夹带格式化或绕过门禁）。
- **门禁自伤与信任边界**：同一个 PR 既改门禁定义（`.github/workflows/**` 含锁文件、`tools/pr_conventions.py`）、又在测试上做减法（删用例、加 skip、放宽断言）时，必须人工复核并写明理由。**「为变绿改门禁」不接受**。机检由 **base 上的检查器副本**执行、PR 快照只作 diff 输入——但工作流定义仍来自 PR 快照（可被替换为空跑或伪造同名检查）；当前仓库级 Actions 策略列表为空且未接入外部检查上报 App，因此机检对恶意 PR 只构成提示，**门禁定义改动的实际信任边界是人工逐行复核**。
- **一个 PR 一个主题**：人判，无自动检查——主题是否单一由评审决定。混杂时拆 PR，不靠描述掩盖。

## commit 粒度

- **一个 commit 是一个有意义的历史节点**：能独立解释、能独立回滚即可；开发期允许细粒度提交以便回溯、Review 与实验。
- **交付面**（tag、[update_log.md](./update_log.md) 小节、Release 正文）才要求语义完整。
- **稳定线 push 是历史整理的不可逆分界**：进稳定线（PR）的内容必须语义完整，**整理发生在开 PR 之前**；稳定线合并由规则集锁定为压扁，历史天然一个主题一个 commit。
- **稳定线禁止对已推送历史 rebase / squash / force push**（AGENTS.md 红线），修正一律新 commit 前进。
- **主题分支不受上述限制**：允许对已推送的主题分支历史 rebase / squash / force push（`--force-with-lease`），改写只落自己的主题分支，不触碰稳定线、不改写别人的分支。

### 退役、改名、目录瘦身类提交

提交前全仓 grep 旧名——模块名、节点前缀、章节号、目录名都算。旧名残留会以幽灵登记（日志站点、注册表条目、文档指针）的形式继续被机检当真，或让指向虚空的指针静默通过。grep 范围含生产代码、测试、工具与现行文档；历史更新说明（[update_log.md](./update_log.md)）按定义保留当期旧名。

### amend 的边界

仅当**两条同时成立**才可 `git commit --amend` 并入上一提交：① 修改仍属于该提交同一逻辑任务的补充 / 修正；② 该提交**未推送**，且该分支没有其他人在用。已推送的 `master` 历史一律新 commit 前进。

### 独立工作区与共享检出

并行或与他人共用检出目录时的最小约束：

1. **每个主题一份独立工作区与分支**：`git worktree add` 或独立 clone 都行，提交落在哪个工作区是确定的。
2. **共享检出不改史、不丢别人内容**：共享索引上的 `amend` / `rebase` / `reset --hard` 一律不做；在共享检出里提交时用 pathspec 只带上本主题的文件（`git commit -m "…" -- <路径>`），提交前 `git diff --cached --name-only` 核一遍。
3. **用完回收**：主题合入后移除工作区（有未提交内容时先确认归属），远端分支由 `delete_branch_on_merge` 自动删除。

环境放在哪、用什么命令跑门禁属个人配置；仓库只要求用 CONTRIBUTING 声明的解释器与验证入口。

## 对外动作先取得确认

稳定线写入（开 / 合 PR）、打 tag、发布、改远端配置一律先向用户确认（AGENTS.md 红线）；发版动作不可逆。**已授权豁免**：`feat/**`、`fix/**`、`chore/**`、`hotfix/**`、`release/**` 主题分支的 push 与历史改写可直接执行、不需逐次确认（AGENTS.md「对外可见的动作」豁免条款）；`--force-with-lease` 只落自己的主题分支，永不触碰 `master` 与那条 `archive` 前缀的只读旧线（任何写入都要单独确认）。**逐次确认不可让的三件**：临时改规则集绕过必需检查（紧急合入的唯一通道）、tag 推送、稳定线历史改写。**紧急合入流程**：检查未绿而确需合入时，`--admin` 在当前规则集配置下会被拒绝（bypass 名单为空）；唯一通道是逐次确认后**临时修改规则集**（网页或 API 暂停必需检查 / 临时加 bypass）、合入后**立即恢复原配置**并复核生效。不设常设 bypass 名单。

---

## 使用流程

| 操作                   | 说明                                                                                              |
| -------------------- | ----------------------------------------------------------------------------------------------- |
| ① 清理临时文件             | 删除 `__pycache__`、`*.pyc`、`*.egg-info`、`build/`、`dist/`、`.pytest_cache/` 等（**不含** `debug/` 调试截图） |
| ② 确定版本号              | 按「当前 dev 系列顺延 / minor 升级开新系列」规则计算，**用户指定优先**                                                    |
| ③ 主题改动先合入（前置）       | 本轮待发的功能 / 修复 / 文档 / CI 改动按 `feat` / `fix` / `chore` 各开一条主题分支 PR、squash 合入 master；确认 CI 绿。release 步骤不夹带这些改动 |
| ④ release 收口           | 从最新 `origin/master` 切 `release/vX.Y.Z[-dev.N]`，只改 [update_log.md](./update_log.md) + [latest_release.json](./latest_release.json)（README 如需一并更新），单独开 PR、squash 合入 |
| ⑤ 打 Tag 并推送            | 取 ④ 的 squash 提交打 `vX.Y.Z[-dev.N]` 轻量 tag 并 push，触发 CI/CD Release                              |
| ⑥ 本地打包验证（可选）         | 跑 `scripts/release/assemble.ps1` 生成 zip + sha256 本地校验                                             |
| ⑦ 全部执行               | 按 ①→②→③→④→⑤ 顺序（⑥ 可选插入 ⑤ 前）                                                                      |

**顺序依赖**：③ 必须先于 ④（release PR 只含版本文档，待发主题须已合入 master）；④ 的日志条目含 ② 定的版本号；⑤ 必须晚于 ④（tag 打在 ④ 的 squash 提交上，该提交才同时含 changelog 与版本标记）。

## 操作详解

### ① 清理临时文件（范围限于构建产物）

1. `git status --short` 先确认工作区只有预期内的改动——出现未跟踪的业务文件时先停下问清归属。
2. 清理构建与测试产物：`__pycache__/`、`*.pyc`、`*.egg-info/`、`build/`、`dist/`、`.pytest_cache/`。这是 AGENTS.md 红线 3「本次自产临时产物」的例外：先列出清单再删，删除走可回撤方式，不做整盘通配符扫描。
3. **不动** `logs/`、`dataset/`、`assets/`、`.venv/`、`debug/`——`debug/` 下的调试截图（ROI 框选定位用）有保留价值，一律不清理。用户配置不在仓内（落 `%APPDATA%/<manifest.ID>/config/`，见 `core/paths.py` 的 `config_dir()`），本步无需处理。

### ② 确定版本号

- 每次 minor 升级后开新 dev 系列：`v0.X.0-dev.1`、`-dev.2` …（如 `v0.15.0-dev.1` → `v0.15.0-dev.8`）
- dev 系列成熟后（用户拍板）才发正式版 tag（如 `v0.13.0`）
- 因此：**dev 序号在当前 minor 系列内检测顺延**，不是「基于最近正式版 tag 算」

| 场景                 | 版本格式                    | 示例                                      |
| ------------------ | ----------------------- | --------------------------------------- |
| 新功能（minor 升级，开新系列） | `v0.(x+1).0-dev.1`      | `v0.15.0-dev.8` → 新功能 → `v0.16.0-dev.1` |
| 同系列 Bug 修复         | `v0.x.y-dev.(N+1)`      | `v0.15.0-dev.8` → 修复 → `v0.15.0-dev.9`  |
| 系列成熟发正式版（用户拍板）     | `v0.x.y`                | `v0.15.0`（SemVer 正式版）                   |
| 正式版后 minor 升级      | 开新系列 `v0.(x+1).0-dev.1` | `v0.13.0` → `v0.14.0-dev.1`             |

**规则**：

1. `git tag --sort=-v:refname` 列出全部 tag（不只看第一条）
2. 判断本次变更类型（minor / patch / 用户指定），按上表计算候选版本号
3. **用户指定版本号优先**：如已明确（如 `v0.16.0-dev.1`），以其为准
4. 格式建议 `v0.x.y-dev.N`（pre-release 段用点，与现有 tag 及 CI SemVer 校验一致）
5. 用正则校验 SemVer：`^v\d+\.\d+\.\d+(-[\w.]+)?$`
6. 输出版本号供确认后再继续

### ③ 主题改动先合入（前置）

本轮待发的功能 / 修复 / 文档 / CI 改动按**一个主题一条 PR**分别合入 master，**不写版本日志、不写版本标记、不打 tag**——那三件事是 ④ ⑤ 的专属动作。这样每个主题 PR 的净增量就是该主题本身，release PR 的净增量就是「发版」这件事（[CONTRIBUTING](../CONTRIBUTING.md)「一个 PR 一个主题」）。

1. 从 `origin/master` 切 `type/slug` 主题分支：`git switch -c <type>/<slug> origin/master`（并行工作时改用独立工作区）
2. `git status --short` 查看未提交改动；提交按 pathspec 直提，避免把无关改动带进提交
3. push 主题分支：`git push -u origin <主题分支>`——只同步/备份，不触发测试（触发面只有 PR、`master` push 与 tag）

**开 PR（主题收口时）：**

1. **先跑全仓门禁再开 PR**：`ruff check .` → `pyright maaracing_master` → 全量 `pytest -q`（用共享 `.venv` 显式路径）。PR 的红挡在稳定线门口，而它们是**串行露出**的：ruff 不绿看不到 pyright，pyright 不绿看不到测试。
2. `gh pr create --base master --head <主题分支> --title "<type>(<scope>): <主题>" --body-file <文件>`（长正文先写临时文件）。
3. **冲突**：单主干下没有假冲突——分支从 master 切出、只含自己的提交，报冲突就是真冲突（期间 master 前进）。先 `git rebase origin/master` 并在本地重跑门禁；仍有内容分叉交用户裁决。冲突态的 PR 建不出 merge ref，`pull_request` 流水线**整个跳过**——「Test 一条都没跑」先查 PR 是否 CONFLICTING，再怀疑 workflow 配置。
4. 合并走 `gh pr merge <N> --squash --subject "<type>(<scope>): <主题> (#<N>)" --body "<正文>"`——**显式给标题与正文**，不要默认值。规则集只允许压扁合并（`--merge` / `--rebase` 会被远端拒绝），master 上一个主题恰好一个 commit；检查未绿时先报告用户，确需绕过时走「对外动作先取得确认」的临时改规则集流程。
5. **PR 是稳定线写入的唯一通道**：不在共享检出里 checkout `master` 本地操作。

**合入之后**：远端头分支由 `delete_branch_on_merge` 自动删除；本地删除主题分支，用了独立工作区的把它移除。下一条主题从最新的 `origin/master` 切。

`release/**` 专用于下一步的收口，不承载功能改动。

### ④ release 收口（单独一条 PR）

从最新的 `origin/master` 切 `release/vX.Y.Z[-dev.N]`，**只改两个文件**，按与主题 PR 相同的流程合入 master（门禁、冲突处理、squash 合并同上）：

1. **[update_log.md](./update_log.md)**：在顶部（最新 `## YYYY-MM-DD` 之后）插入新版本小节。**这是面向玩家的更新说明，不是开发日志**——收录判据与禁止项见 [docs/README.md](./README.md)「update_log 收录判据」。

   ```markdown
   ## YYYY-MM-DD

   ### vX.Y.Z[-dev.N] 一句话主题 🏷️

   - **新增：** …
   - **改进：** …
   - **修复：** …
   - **移除：** …
   ```

   - 每条都过一遍判据：**玩家能看到什么不同？** 答不出的删掉；没有内容的分类不写
   - 变更来源是 `git log <上个 tag>..HEAD`，取的是 ③ 已经合入的各主题提交——过程细节已在 commit message，不重复搬进本文
   - 让用户确认或编辑日志内容再写入
   - 若功能列表 / 项目结构涉及 README.md，在 ③ 的对应主题 PR 里一并更新，不放到 release PR

2. **[latest_release.json](./latest_release.json)**（程序内「检查更新」的唯一信源）。`download_url` 保持不变；CI **不回写此文件**（master 受分支保护），漏写会造成「Release 页面已有新版，但玩家软件里永远收不到更新提示」的错位。客户端在 `channels` 存在时**按渠道取自己的条目**，所以按发布类型改对应字段：

   | 发布类型 | 顶层 `tag` / `version` / `published_at` | `channels.stable` | `channels.preview` |
   | --- | --- | --- | --- |
   | 预发布（`-dev.N`） | 改成新版本 | 不动（正式渠道收不到预览） | 改成新版本 |
   | 正式版 | 改成新版本 | 改成新版本 | 改成与正式版同值，不落后于稳定版 |

   渠道条目只有 `tag` / `version` 两个字段（`published_at` 只在顶层）。两个渠道都改错或漏改，对应渠道的客户端就永远停在旧版本——这是本步唯一的静默失败点。

Release 正文由 `extract_changelog.py` 从 tag 那份 update_log 抽取，所以日志与标记必须在同一条 release PR 里、一起落在 tag 之前。

#### 更新包的完整性锚点（GitHub 资产摘要）

便携更新在下载完资产后做**两道**摘要核对，第二道是跨系统的：

1. 自研清单里的 `sha256` / `tree_sha256`（`MaaRacingMaster-<ver>-update.json`）——只证明「包没在这里被改坏」，因为清单和包在同一台服务器上，一起被换时它自身仍然自洽；
2. **GitHub 侧对同一资产记录的 `digest`**（`GET /repos/{owner}/{repo}/releases/tags/{tag}` 的 `assets[].digest`，形如 `sha256:<64 位十六进制>`）与本机算出的摘要比对。GitHub 在上传时计算这份摘要、对外提供且不可变（[REST 文档](https://docs.github.com/en/rest/releases/assets)、[2025-06 上线公告](https://github.blog/changelog/2025-06-03-releases-now-expose-digests-for-release-assets/)）。

**判定口径：传输归镜像、哈希归 GitHub**。安装包可以从 CNB / 自建镜像下载，但摘要锚点始终比对 GitHub 侧发布资产 digest。检查阶段先试取 GitHub 摘要：取得到（API 可达、能定位同源仓库、资产有 digest、tag 与清单相符、GitHub 上有该资产）才允许一键升级；拿不到——API 不可达、无令牌、资产没有 `digest`（2025-06 之前发布或非 GitHub 上传）、算法不是 sha256、tag 与清单不符、GitHub 上找不到该资产——不进入一键升级，只给手动下载入口，文案写明「未从 GitHub 取得可比对的外部摘要，请到发布页核对摘要后手动安装」，**不**退化成只信自研清单。

**清单自身也在锚点里**（发布流水线本来就把它作为 Release 资产上传，见 `.github/workflows/release.yml`）：客户端把拉回的 `<ver>-update.json` **原始字节**算 SHA-256，与 GitHub 上同名资产的 `digest` 比。这条堵的是「改写清单指向同发布下的另一份合法资产」——`full.file` / `full.files` / `tree_sha256` 全改成自洽值也能过自研校验，但改不动 GitHub 上这份清单的摘要。

**另外两条自洽判据**：`tag` 必须等于 `v` + `version`（否则镜像可以给一份「自称更高版本、实际指向旧包」的清单把人一路降级）；`prerelease` 标记、版本号是否带预发布段（`+` 之后的构建元数据不参与）、清单 `channel` 三者不能矛盾（预发布版不许当稳定版推）。

**逐源核，不整体降级**：镜像露出的高版本若拿不到摘要，只把**这个来源**降成手动下载，不遮蔽另一个来源可装的版本；自动检查遇限流也不会清掉已经确认过的可用目标（只有手动检查才如实退回手动下载入口）。一次检查只花 1 次 API 请求，下载阶段复用检查阶段取回的发布详情，不再发第二次。

**程序不会在后台替你安装更新**：后台只做「检查有没有新版本」，下载要你点、安装要你点；点完才把候选包交给更新器、退出进程替换，没有「睡一觉醒来版本变了」这条路。本地目录等纯离线来源没有 GitHub 对应物，维持手动入口，不去硬接 GitHub API。

**它挡什么、挡不住什么**：能挡传输被改、镜像或自建源上的包被替换、清单与包一起被换；**挡不住** GitHub 账号被盗后同时替换资产与 digest（那种情况下两边仍一致）。它不等价于签名——发布侧私钥签名 + 客户端内置公钥、以及 SLSA attestations（出处证明）都留作后续待办，本轮不做。账号匿名调用 GitHub API 限额 60 次/小时/IP，一次更新检查只花 1 次。

**commit 与合并**：squash subject 用 `release: vX.Y.Z[-dev.N] 一句话主题`——**与普通主题 PR 不同，不带 `(#N)`**。功能主题 PR 用 `<type>(<scope>): <主题> (#<N>)`，且**不夹带版本日志与版本标记**。`release/**` 在 test.yml 的 push 分支表里，推上去自带一轮全量 CI——PR 流水线与分支流水线各跑一次，**同一提交两边结论可以不同**（计时类断言吃不住负载差），红的先本地复现再定性。

**合入后**：确认工作区干净（`git status --porcelain` 无输出）、CI 绿，再进入 ⑤。

### ⑤ 打 Tag 并推送（触发 CI/CD）

tag 只打在 ④ 那条 release PR 的 squash 提交上，**不打在功能主题 PR 上**：

1. `gh pr view <N> --json mergeCommit --jq .mergeCommit.oid` 拿到 release PR 的 merge commit SHA；**先 `git fetch origin master`**（刚合并时本地可能还没有该对象、或跟踪引用尚未更新）；再核 `git merge-base --is-ancestor <sha> origin/master` 成立、且 `git rev-parse <sha>^{tree}` 与验收过的 release HEAD 树一致（不一致说明合并带了额外解决残留，先查清）。
2. `git tag <tag> <sha>`（0.x 阶段通常为 pre-release；本仓库自 v0.12 起统一用**轻量 tag**，`git cat-file -t refs/tags/<上一个>` 可验类型）。**不要省略目标提交**：`git tag <tag>` 默认打在本地 HEAD（可能停在主题分支）上，`git tag <tag> origin/master` 则会随其他 PR 合入而前进——两者都不绑定本次验收。
3. push tag：`git push origin <tag>`（tag 已绑定本次 squash 提交，不随 master 前进；不在共享检出里切分支）
4. **push 前必须向用户确认**（发版动作不可逆）
5. push tag 触发 GitHub Actions（[release.yml](../.github/workflows/release.yml)），流水线 = `test`（pytest、ruff、pyright、真源与卫生机检、Shell 编译）→ `release`（创建 GitHub Release **草稿**，正文含下载指引；sdist/wheel 只构建验证、不上传）→ `win-build`（`assemble.ps1` 组装解压即用 win-x64 zip + 本地 sha256，并生成可选模型包，一并补传到该草稿；两个资产上传完成后由 action 把草稿转为公开，随后校验「已公开且资产齐全」）→ `cnb-release`（同步 zip/模型包与正文到 CNB）。草稿不可见，因此构建失败只留下草稿，不会出现没有下载包的公开页面
6. **tag 触发的工作流与 master push 的工作流 checkout 语义不同**：前者完整历史（拿得到 tag），后者 `--no-tags` 浅克隆。因此「master 的 Test 红、Release gate 绿」可以同时成立，排查时先分清是哪条流水线

### ⑥ 本地打包验证（可选）

```powershell
powershell -File scripts\release\assemble.ps1 -Version <版本号> -RepoRoot <仓库根> -OutRoot scripts\release
# 或复用已验证 runtime 加速：-SourceRuntimeDir <先前构建的 runtime\python 目录>
```

- 输出 `MaaRacingMaster-<版本>-win-x64.zip` + `.sha256`
- 自检：embedded Python import `maa/onnxruntime/cv2/numpy/rapidocr/windows_capture` + `maaracing_master` 打印 `__version__`
- 注意 `-HostPython` 必须为 3.11（cp311）以匹配 embedded runtime；`-SkipPublish` 仅当 GUI 源指纹一致时复用缓存
- 默认包不含深度/线观测权重，由可选模型包分发；要出离线全量包加 `-WithModels`
- **模块资产落点与版本绑定边界**：整目录替换式升级会整体替换程序内容目录，因此模块发起的下载资产（如模型权重）**严禁下进程序内容根**，一律落在用户数据根 `data/<manifest.ID>/`（经 `core/paths.py` 的 `module_data_dir()` 校验，禁止越界），已安装资产按内容摘要分目录跨程序版本复用。**禁止设置全局 `latest` 指针**（多版本程序共用用户目录会导致资产与程序版本不匹配）；文件清单、尺寸与 SHA256 归插件代码，发布 tag、资产文件名、包哈希与展开尺寸由构建生成的下载描述随主包分发（同 tag 资产不可变检查见 `.github/workflows/release.yml` 与 `tests/test_model_download_descriptor.py`）。
- 本步需要 MSVC（编译 native Launcher）。没有本机 MSVC 时改用云端 `package-test.yml` 验证同一脚本（Windows runner + `mlocati/setup-msvc`），产物只上 artifact、不发布

### 不发版模式（不动程序代码 → 不 tag）

**适用**：本次改动只涉及文档 / CI / 元数据，**不触碰运行时程序代码**——此时不需要新的安装包，**不打 tag、不触发 release**；改动走常规 `chore/<slug>` 主题分支 PR 进稳定线（稳定线受规则集保护，不能直推）。

**判定「是否动程序代码」**：用 `git diff --name-only` 检查本次即将提交的文件，凡落入下列**程序路径**即视为「需要出包」：

- `maaracing_master/**`（Python 运行时代码）
- `apps/**`（C# / XAML GUI）
- `maaracing_master/plugins/*/resources/models/**`（模型权重）、`maaracing_master/**/resources/**`（识别资源与模板）
- `requirements*.txt`、`scripts/release/requirements-runtime-lock.txt`

**反之（纯文档 / CI / 元数据，不发版）**：`*.md`、`docs/**`、`.github/**`、`pyproject.toml`（仅元数据 / extra 调整，不影响 win 包 runtime 的 lock 依赖）。

**不发版模式流程**：

1. 从 `origin/master` 切 `chore/<slug>` 主题分支提交（纯文档 / CI / 元数据改动统一用 `chore` 前缀）
2. **不写 update_log**——纯文档 / CI / 元数据改动玩家感知不到，按收录判据一律不进（过程已在 commit message）
3. push 主题分支后开 PR 合入（push 主题分支不触发测试，PR 才跑）
4. **不打 tag、不触发 release**；改动随常规 PR 进稳定线

**技术背景**：GitHub Actions 的 `push` tag 事件**不支持** `paths` / `paths-ignore` 过滤，无法在 trigger 声明层区分「纯文档 tag」与「程序 tag」，故本项目用**流程约定**而非 workflow 自动检测——纯文档改动一律不 tag，只有程序代码有实质改动、需要新产物时才走完整发版。

---

## 版本管理规范

版本事实以 git tag 为准；本节只写规则口径。

- **Git Tag 是唯一信源**：禁止手动改源码版本号，`setuptools-scm` 从 tag 自动推导（写入包内的版本模块，属构建产物、不入库）
- **发布模式**：功能 / 修复按主题从 `origin/master` 切 `type/slug` 分支，各自开 PR 并 squash 合入稳定线 → 切 `release/vX.Y.Z[-dev.N]`，只含 update_log 与版本标记，单独开 PR 合入 → tag 打在该 release 提交上 → push tag 触发 CI/CD
- tag 触发 CI 时 `test` 会先跑 pytest，测试失败不发布
- **版本标记**：顶层是最新发布，`channels` 是客户端按渠道取更新的入口；发布类型与要改字段的对应关系见 ④，本节不再重复
- **CNB 镜像**：`.github/workflows/mirror-to-cnb.yml`（master push 自动 git 镜像同步到 cnb.cool）
- **云端打包验证**：[package-test.yml](../.github/workflows/package-test.yml)（push `**/*-pkgtest` 或手动触发，只上传 artifact，不创建 Release；版本号读 latest_release.json）。触发方式：在主题分支上开 `chore/<slug>-pkgtest`，推它即跑一轮 Windows 打包
