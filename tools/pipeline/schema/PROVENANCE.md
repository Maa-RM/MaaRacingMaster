# 本目录三份 schema 的来历与版本锚

本目录三个文件不是一类东西，混着改一定会出事：`pipeline.schema.json` 是**上游官方原文快照**，
两份 `custom.*.schema.json` 是**本仓库的生成物**。改哪个、怎么改、怎么升级，见下面分节。

## 1. `pipeline.schema.json`：上游快照（不许手改）

- 上游仓库：<https://github.com/MaaXYZ/MaaFramework>
- 上游路径：`tools/pipeline.schema.json`
- 本仓库首次入库：commit `b660cd6`（2026-09-09），此后未见修改
- 本地字节数：183,770 B
- 本地 sha256：`6ff70fa7207c11767d7cf93b6bb050f9c8d008197f8b0c941699b58d63e5d3ed`
- 行数：4,484

**对应哪个上游版本：`7ee7bd3`（逐字节相同，已实测确认，不是推定）。**

核对方法（可重跑）：取 `https://raw.githubusercontent.com/MaaXYZ/MaaFramework/7ee7bd3/tools/pipeline.schema.json`，
下载后算 SHA-256 与本地比对 —— 两边均为 183,770 B、`6ff70fa7207c11767d7cf93b6bb050f9c8d008197f8b0c941699b58d63e5d3ed`，
**逐字节一致**，故版本锚可以直接写这个 commit。

早前只能给「推定区间」的原因与当时的实测（保留备查，说明为什么没定位到）：各发布 tag 的同名文件
与本地都不相同——

| 上游 ref | 该文件字节数 | 与本地一致 |
|---|---|---|
| `v5.11.1` / `v5.12.3`（两者该文件相同） | 174,358 | 否 |
| `v5.13.0` | 181,222 | 否 |
| **本地快照** | **183,770** | — |
| `v5.14.0` | 186,006 | 否 |
| `v5.15.0` / `v5.16.0`（两者该文件相同） | 186,967 | 否 |
| `main` @ `9fb00c0`（2026-11-17） | 189,780 | 否 |
| **`7ee7bd3`** | **183,770** | **是（sha256 相同）** |

即：本地快照**不是任何发布 tag 的原文**（字节数落在 5.13.0 与 5.14.0 之间），而是主分支上
`7ee7bd3` 这一版；`7ee7bd3` 不保证等于某个 tag，故版本锚以 **commit sha** 记，tag 只能作旁证。
当时没定位到具体 commit 是因为查上游该文件提交历史需要 GitHub API 且被限流；后来直接按 sha 取
raw 原文比对，一步坐实（**用 commit / tag 取 raw + 算哈希，不依赖转述**）。

**版本锚只能组合记**：这份 schema 内部**没有** `$id`、**没有**版本字段，单看文件无法判断版本。
可长期引用的锚是「上游仓库 + 该 tag/commit 下的 `tools/pipeline.schema.json`」这一对，
加上本地字节数与 sha256；按 tag 固定的 raw 形如：

- <https://raw.githubusercontent.com/MaaXYZ/MaaFramework/v5.16.0/tools/pipeline.schema.json>

仓库内与上游版本有关的既有记录（升级时要一起看，别只改这一份文件）：

- `requirements.txt`：`maafw>=5.11.1,<6`
- `scripts/release/requirements-runtime-lock.txt`：`==5.12.3`（发版实际锁的运行时）
- `docs/MAAFW_GUIDE.md`：5.12.3 为实测基准

注意「运行时锁 5.12.3」与「本快照推定在 5.13.0 之后」不是矛盾——锁的是 runner 依赖版本，
快照是编辑器提示用的协议定义，两者可以不同步；但**若上游协议在这段区间内改了字段语义，
以运行时实际版本的行为为准**（真机行为由锁定的 5.12.3 决定，schema 只影响编辑器提示）。

**升级动作**：整份替换该文件为上游新版原文（不要手工合并），然后跑一遍
`tools/pipeline/truth.py` + `tests/test_bridge_contract.py`，确认 `$ref` 指向的两份 custom
片段仍被同一套壳挂载（上游若改了 `CustomRecognitionSchema` / `CustomActionSchema` 的挂载层，
两份片段的作用位置就变了，必须重新核对）。

## 2. `custom.recognition.schema.json` / `custom.action.schema.json`：本仓库生成物

这两个文件**不是上游文件**。上游同名路径只是空槽（`{}`），供使用者自己填：

- <https://raw.githubusercontent.com/MaaXYZ/MaaFramework/main/tools/custom.recognition.schema.json>
- <https://raw.githubusercontent.com/MaaXYZ/MaaFramework/main/tools/custom.action.schema.json>

上游也不提供生成器，只有一份手写示例与一个只做校验的 `tools/check_interface_schema.py`
（官方示例：<https://raw.githubusercontent.com/MaaXYZ/MaaFramework/main/test/schema/custom.recognition.schema.json>）。
所以「参数里能写哪些键」这个契约在官方层面是**由注册方自负**的：官方把
`custom_recognition_param` / `custom_action_param` 定义成 `jsonDefaultObject`（任意 JSON、
无类型约束），框架原样透传、不解析内部键。

本仓库的这两个文件由 `tools/pipeline/gen_schema.py` 从
`maaracing_master/core/bridge_contract.py`（桥参数契约表）渲染而来，**禁止手改**：改键请改
声明表，然后重跑生成器。

**文件名与相对路径是契约的一部分**：`pipeline.schema.json` 通过
`./custom.recognition.schema.json`、`./custom.action.schema.json` 两个同目录相对 `$ref`
把它们挂进官方快照（见该文件 `$defs.CustomRecognitionSchema` / `$defs.CustomActionSchema`），
改名或换目录即断链，编辑器提示会整体失效。

生成与校验：

- 重生成：`.venv\Scripts\python.exe tools/pipeline/gen_schema.py`
- 只校验：同上加 `--check`（与声明表结构比对 + 渲染两次逐字节一致）
- 三方对齐（声明表 ↔ 实现 ↔ 生成物）：`.venv\Scripts\python.exe -m pytest tests/test_bridge_contract.py -q`

## 3. 复核这份 provenance 的方法

1. 算本地哈希：`Get-FileHash tools/pipeline/schema/pipeline.schema.json -Algorithm SHA256`，
   与上面第 1 节的值比对；文件被动过则哈希变。
2. 取上游候选版本原文：把任意 tag 代入
   `https://raw.githubusercontent.com/MaaXYZ/MaaFramework/<tag>/tools/pipeline.schema.json`，
   再算哈希与字节数，按第 1 节表的口径重做夹逼。
3. 坐实到具体 commit（已做）：把 `7ee7bd3` 代入上面的 `<ref>` 位置取原文、算哈希，
   与第 1 节比对；相等即锚定该 commit。换上游版本时按同一流程重做（新 ref 取 raw → 比对
   → 改本文档的字节数/哈希/commit 三处）。
