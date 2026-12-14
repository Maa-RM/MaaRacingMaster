# -*- coding: utf-8 -*-
"""跳过清单的静态视图：`tools/skip_inventory.py` 必须扫得动，且不许有「无理由跳过」。

为什么只锁这两件事：跳过本身是合法的（本机没有 windows-capture、没有手柄、没有
无头浏览器都不可能造出真值），但**不写理由的跳过等于静默降级**。CONTRIBUTING 已把
「跳过必须写清缺什么」写成规则，之前只靠 review 拦；这里把它变成可机检的一条：
新增一处 `skipif`/`pytest.skip` 却把 reason 省掉，本文件红。

不锁数量：用例会正常增减，钉死数字只会逼人改测试而不是改行为。数量只作信息打印，
真正的清单看 `python tools/skip_inventory.py`（CI 日志里的那份来自 `pytest -ra`）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from tools import skip_inventory as inv  # noqa: E402


def _rows():
    return inv.collect(include_archive=False)


def test_inventory_scans_current_suite():
    rows = _rows()
    assert len(rows) >= 30, f"只扫到 {len(rows)} 个文件有跳过点，扫描面可能断了"
    sites = sum(len(r["hits"]) for r in rows)
    assert sites >= 50, f"只扫到 {sites} 处跳过点，扫描面可能断了"
    print(f"\n[skip] {len(rows)} 个文件 / {sites} 处跳过点")


def test_every_skip_states_why():
    silent = [
        f"{row['file']}:{hit['line']}"
        for row in _rows()
        for hit in row["hits"]
        if not hit["reason"].strip() or hit["reason"].startswith("（未写 reason") or hit["reason"].startswith("（未给 reason")
    ]
    assert not silent, "以下跳过点没写理由（等于静默降级）：\n" + "\n".join(silent)


def test_reasons_map_to_actionable_categories():
    """归因不能大面积落到「其他」——否则这份清单只是把 reason 抄了一遍。"""
    cats = {hit["category"] for row in _rows() for hit in row["hits"]}
    assert "缺完整运行时依赖（maa / windows-capture / cv2 等）" in cats
    assert "缺无头浏览器（或缺 --dump-dom 能力）" in cats
    assert len(cats) >= 4, f"归因只有 {len(cats)} 类：{cats}"


def test_table_and_json_are_consistent():
    rows = _rows()
    table = inv.as_table(rows)
    payload = json.loads(
        json.dumps({"files": len(rows), "sites": sum(len(r["hits"]) for r in rows)}, ensure_ascii=False)
    )
    assert f"{payload['files']} 个测试文件有跳过点" in table
    assert "| 文件 | 处 | 触发条件 | 原因 | 归因 |" in table
