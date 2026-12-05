# ADR-0029（arch-global）：识别件选型定为「文字优先三问」，文字目标不再裁模板

- **状态**：`amended by ADR-0030`（仅决策 2 中「原生 `ColorMatch`」分支被收窄为「原生只作协议对照」；三问顺序、文字优先与存量政策仍生效）
- **日期**：2026-11-29
- **决策者**：用户（质询「项目是不是太依赖到处取图」并拍板文字优先）
- **相关**：[`docs/MAAFW_GUIDE.md`](../MAAFW_GUIDE.md) §5.3 决策表、[`maaracing_master/core/CODE_WIKI.md`](../../maaracing_master/core/CODE_WIKI.md) §1.10（导航桥）/ §1.11（OCR 引擎）、[ADR-0001](0001-arch-global-分层靠引用方向不靠目录.md)（分层）

## 背景

项目识别件的历史形态是**模板先行**：racing 遗产加「`MaaRM_Template` 是唯一识别桥」的现状，让 [`MAAFW_GUIDE.md`](../MAAFW_GUIDE.md) §5.3 决策表的「找按钮/图标 → TemplateMatch（默认选择）」长期被当作**文字按钮**的默认答案。每个模块为此维持一套图标采集流程（720p 无损原图裁剪、校准台标 ROI、truth 存在性审计），每张模板都是换肤/换版的潜在失效点——车队经营模块编制时，仅按钮与铭牌就计划裁 6 张模板。

缺口在桥而不在认知：`MaaRM_Ocr`（roi 内 det 分块 + 按文案取块的定位桥）2026-11-29 才补上——此前 OCR 只有 advance 的「未知页文字兜底」通路，没有「已知文案定位」形态，文字目标想走 OCR 也没有通路。motorcade 编制时做了全量对照实验，同时推翻了「OCR 慢」的性能顾虑。

## 决策

新编 pipeline 节点时，识别件按**三问**选择，顺序即优先级：

1. **目标语义是文字吗？** → `MaaRM_Ocr` 优先。文案跨版本比皮肤稳定、零素材（免采集/免校准/免换肤失效）。两条硬规则：`expected` 必须取**单个识别块内的稳定短语**（det 按视觉行分块，跨行短语必被拆开——刷新弹窗「剩余刷新次数」跨行拆块实证，改「刷新并查看下一批」后命中）；`roi` 必须收紧到目标文字（宽 roi 串字，「经营」条带稍宽即读成「色经」）。
2. **需要颜色或连通形态语义吗？**（红/灰态分色、稀有度、气泡/点行这类非文字形状）→ 原生 `ColorMatch`（数色块，`connected` 按「独立个体数总数 / 连通体取最大块」选择）或模板（`rgb_strict` 分色）。OCR 不感知颜色。
3. **节拍扛得住吗？** 紧 ROI det 实测 21~49ms（引擎首载 ~0.9s，进程内单例、一次性），与多尺度模板同量级——dwell 600ms 节拍下 OCR 节点无性能障碍。性能顾虑只在「每帧多锚点」的高频感知循环成立，那类本就不走 pipeline 图。

**存量政策**：已真机验证的既有链（启动链等）**不回头改造**——其文字目标用模板属历史欠账，改造收益低于回归成本；政策对新模块与新节点全量执行。motorcade 为首个全量实践：全模块新裁模板 **1 张**（绿箭头，抽象符号），8 个文字目标实测全命中。

## 后果

**收益**：素材负担从「图标集」缩到「符号集」；文字目标获得换肤/换版鲁棒性；采集流程（无损截图 → 校准台裁图 → truth 审计）对文字目标整体豁免；新模块的起跑成本显著下降。

**代价与约束**：

- `MaaRM_Ocr` 无色彩断言参数——「红态可用/灰态禁用」类状态色目标不能只靠 OCR，须 ColorMatch/模板补色，或依赖上游结构性门控（如完赛探针全绿才进面板）。
- `expected` 短语有跨行陷阱：新文字目标**必须先抽帧实测块结构再写节点**，不许可凭文案猜。
- 字形风格化（描边/发光字体）的识别率风险逐节点存在——每个新 OCR 节点首次上线须真机验证，与模板节点同命。
- 引擎首载 ~0.9s 落在进程首个 OCR 调用（单例，进程生命周期一次）。

**被否方案**：

- **存量链全量改 OCR**：启动链已真机验证且每次启动只跑一遍，回归成本实、收益低；改造留给自然演进，不做一次性大重写。
- **MAAFW 原生 OCR 识别器**：项目 Resource 未随框架 OCR 模型，原生 OCR 实际不可用（§5.3 注记）；文案定位统一走自研桥 `MaaRM_Ocr`。
- **det 关闭的 rec-only 形态进桥**：位置未知时 rec-only 无框可点；桥定为单一路径（roi 内 det 分块 + 按文案取块），不留双路径。

## 证据

- **实证**：`maaracing_master/plugins/motorcade/tests/fixtures/motorcade_race_1129_notrun.png` / `motorcade_race_1129_done.png` / `motorcade_map_1129_s*.png` 与用户 2026-11-29 流程录像帧——8 个文字目标（地图铭牌「赛事中心」、面板标题、「一键派遣」、「确认」、「签约」、「下一个」、「替换」、「车队经理模式」）全部命中，紧 ROI det 21~49ms、引擎首载 ~0.9s；「剩余刷新次数」跨行拆块 → 改块内短语后命中。
- **机检**：`tests/test_core_ocr.py`（`recognize_blocks_in` 裁剪/映射/退化语义）、`tests/test_nav_ocr.py`（`pick_expected_block` 判定与桥降级语义）、[`maaracing_master/core/bridge_contract.py`](../../maaracing_master/core/bridge_contract.py) 的 `MaaRM_Ocr` 声明（参数契约唯一真源，`tools/pipeline/schema/custom.recognition.schema.json` 由它渲染，`tests/test_bridge_contract.py` 用 AST 双向比对实现）。
- **一手核查**：[`docs/MAAFW_GUIDE.md`](../MAAFW_GUIDE.md) §5.3 决策表（原文「找按钮/图标 → TemplateMatch 默认」，本 ADR 对文字按钮收窄该默认，决策表已同步）；[`maaracing_master/core/ocr.py`](../../maaracing_master/core/ocr.py) `BLOCK_DET_*` 注释（det 成本实测谱系：整帧 0.7s → 下半屏 0.5s → 紧 ROI 数十 ms）。
