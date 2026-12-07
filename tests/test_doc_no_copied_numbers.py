# -*- coding: utf-8 -*-
"""文档层真源守卫：正式文档不得抄录可机检的真源数值或沿用退役 v3 表述。

判据出处：AGENTS.md「知识路由」的数值禁令。守则若只靠 agent 记性必然复发，
本文件是其机检形态。

当前锁定两类已实证漂移的抄录：
- 「<数字> 阶段」——阶段清单的唯一真源是该活动的声明（模块 `STAGE_ORDER` 或活动配置）；
- 「NavKit v3」——v3 五段 schema 已整删，现存形态为 v4。

范围覆盖现役正式文档（AGENTS / CONTRIBUTING / docs / apps / tools / templates）；
`update_log.md`（版本历史）与 `RULES.md`（游戏规则外部事实）不在此列。
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _docs() -> list[Path]:
    docs = [
        REPO / "AGENTS.md",
        REPO / "CONTRIBUTING.md",
        *sorted((REPO / "docs").glob("*.md")),
        *sorted((REPO / "apps").glob("**/README.md")),
        *sorted((REPO / "tools").glob("*.md")),
        *sorted((REPO / "tools").glob("*/README.md")),
        *sorted((REPO / "templates").glob("**/*.md")),
    ]
    return [p for p in docs if p.is_file() and p.name != "update_log.md"]


DOCS = _docs()

# 阶段数抄录：数字紧邻「阶段」（允许中间一个空格）；(?<![\d.]) 排除
# 「### 2.2 阶段流程」这类节号——前导点/数字说明它是编号而非抄录值
STAGE_COUNT = re.compile(r"(?<![\d.])\d+\s*阶段")
# v3 资产表述：NavKit 与 v3 紧邻（「v3→v4 迁移史」类叙述用「→」隔开，不误伤）
V3_ASSET = re.compile(r"NavKit\s+v3(?!\s*→)")


def test_docs_carry_no_copied_stage_counts():
    offenders = []
    for doc in DOCS:
        for i, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
            if STAGE_COUNT.search(line):
                offenders.append(f"{doc.relative_to(REPO)}:{i}: {line.strip()[:80]}")
    assert not offenders, (
        "文档抄录了阶段数——改为指向该活动的阶段真源（模块 STAGE_ORDER 或活动配置）：\n"
        + "\n".join(offenders)
    )


def test_docs_carry_no_v3_asset_claims():
    offenders = []
    for doc in DOCS:
        for i, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
            if V3_ASSET.search(line):
                offenders.append(f"{doc.relative_to(REPO)}:{i}: {line.strip()[:80]}")
    assert not offenders, (
        "文档仍以「NavKit v3 资产」描述现行形态（v3 schema 已整删）：\n"
        + "\n".join(offenders)
    )
