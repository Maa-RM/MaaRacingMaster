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


SYNTHETIC = """
import pytest

needs_model = pytest.mark.skipif(not HAS_MODEL, reason="缺模型文件")


@pytest.mark.skip(reason="整个文件依赖真机运行时")
def test_unconditional():
    pass


@needs_model
def test_alias():
    pass


def test_body_keyword():
    pytest.skip(reason="本机无手柄")
"""


def test_scanner_sees_every_skip_form(tmp_path: Path):
    """四种写法都要被清点：无条件 `@pytest.mark.skip`、文件内别名装饰器、
    函数体 `pytest.skip(reason=...)`（关键字）、以及常规 `skipif`。

    只认 `@pytest.mark.skipif` 会把这几种整片漏掉——漏掉的跳过等于那层门禁在清单里
    不存在；而把 `reason=` 当成「没写理由」则是反向误报。
    """
    path = tmp_path / "test_synthetic.py"
    path.write_text(SYNTHETIC, encoding="utf-8")
    hits = inv.scan_file(path)
    conds = [hit["condition"] for hit in hits]
    reasons = [hit["reason"] for hit in hits]
    assert "无条件跳过" in conds, f"无条件 skip 未识别: {conds}"
    assert any(cond.startswith("@needs_model") for cond in conds), f"别名装饰器未识别: {conds}"
    assert any("not HAS_MODEL" in cond for cond in conds), f"skipif 条件未识别: {conds}"
    assert "函数体内跳过" in conds, f"函数体 skip 未识别: {conds}"
    assert "本机无手柄" in reasons, f"reason= 关键字被当成没写理由: {reasons}"
    assert "缺模型文件" in reasons, f"别名 reason 未带出: {reasons}"
    assert not any(r.startswith("（未写 reason") for r in reasons), f"误报缺理由: {reasons}"
