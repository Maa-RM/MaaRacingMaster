# -*- coding: utf-8 -*-
"""桥识别器的缺省参数：数值、与原生不同这件事，以及「代码里不许再写字面量」。

这不是识别率测试，是**静默变更**的防线：桥与原生同名键的默认值故意不同（0.75 / 40 /
true / 0.5 对 0.7 / 4 / false / 0.3），而真源里仍有大量节点靠缺省值工作——有人若
「顺手改齐」或把某个字面量写回调用点，判定条件会成批改掉却没有任何报错。
判据口径见 MAAFW_GUIDE §5.3「桥与原生同名键的默认值不同」。
"""
from __future__ import annotations

import json
from pathlib import Path

from maaracing_master.core import nav_graph as ng

FIXTURE = Path(__file__).parent / "fixtures" / "bridge_defaults.json"

# fixture 键 → nav_graph 里的常量名
CONSTANTS = {
    "template_threshold": "DEFAULT_TEMPLATE_THRESHOLD",
    "guard_threshold": "DEFAULT_GUARD_THRESHOLD",
    "settle_threshold": "DEFAULT_SETTLE_THRESHOLD",
    "colormatch_method": "DEFAULT_COLORMATCH_METHOD",
    "colormatch_connected": "DEFAULT_COLORMATCH_CONNECTED",
    "ocr_confidence": "DEFAULT_OCR_MIN_SCORE",
}


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_bridge_defaults_match_the_locked_values():
    """代码里的常量必须等于登记值——改默认值就得同时改这份对照表。"""
    data = _fixture()
    for key, const_name in CONSTANTS.items():
        assert hasattr(ng, const_name), f"nav_graph 缺常量 {const_name}"
        assert getattr(ng, const_name) == data[key]["bridge"], (
            f"{const_name} 与登记值不一致：代码 {getattr(ng, const_name)!r} / "
            f"登记 {data[key]['bridge']!r}")


def test_bridge_defaults_stay_different_from_native():
    """「与原生不同」是决策不是疏漏：真对齐了就得连文档与回归一起改，不能悄悄发生。"""
    data = _fixture()
    for key, entry in data.items():
        if key.startswith("_"):
            continue
        assert entry["bridge"] != entry["native"], (
            f"{key} 的桥默认值已与原生相同，请同步 MAAFW_GUIDE §5.3 与本测试")


def test_no_literal_defaults_left_at_call_sites():
    """调用点不得再写字面量：常量被绕开时，上面两条断言就失去意义。"""
    src = Path(ng.__file__).read_text(encoding="utf-8")
    literals = (
        'p.get("threshold", 0.75)',
        'guard.get("threshold", 0.75)',
        'settle.get("threshold", 0.8)',
        'p.get("method", 40)',
        'p.get("connected", True)',
        'p.get("min_score", 0.5)',
    )
    left = [s for s in literals if s in src]
    assert left == [], f"这些调用点还写着字面量默认值：{left}"
