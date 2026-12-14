# -*- coding: utf-8 -*-
"""`daily_claim/RULES.md` 与实现的一致性：游戏规则事实不能只活在文档里。

为什么锁这层：RULES.md 收口了三处散落的事实（模块边界说明、pipeline 节点 `_label`、
manager_daily 的每日任务数据表）。文档与实现分家是这类文件最常见的死法——数值改了、
文档没改，下一个人按文档改就改错。这里把「文档里写的数」与「图里跑的 / 表里存的数」
钉在一起：改任一边而不改另一边，本文件红。

口径：RULES.md 里出现的坐标、计数、阈值必须是**实现当前取用的值**；真机重测改了
实现，文档同步改，测试即恢复绿。
"""
from __future__ import annotations

import json
import re

from maaracing_master.plugins.daily_claim import PLUGIN_DIR
from maaracing_master.plugins.manager_daily import PLUGIN_DIR as MANAGER_DIR

RULES = PLUGIN_DIR / "RULES.md"
GRAPH = PLUGIN_DIR / "resources/pipeline/daily_claim.json"
TASKS = MANAGER_DIR / "resources/data/manager_daily_tasks.json"


def _doc() -> str:
    return RULES.read_text(encoding="utf-8")


def _graph() -> dict:
    return json.loads(GRAPH.read_text(encoding="utf-8"))


def _tasks() -> dict:
    return json.loads(TASKS.read_text(encoding="utf-8"))


def test_rules_doc_exists_and_states_its_nature():
    text = _doc()
    assert text.startswith("# 每日奖励领取"), "标题要指明这是本插件的游戏规则事实"
    assert "外部事实" in text, "必须写清「这是游戏事实，不是仓库设计选择」"
    assert "复核记录" in text and "| 日期 |" in text, "缺复核记录表：事实无从追溯"


def test_chest_numbers_match_task_table():
    """210 钻 / 6 个完成任务 / 5 点重置：文档与数据表同源。"""
    text, data = _doc(), _tasks()
    assert data["chest_required_completed"] == 6
    assert data["chest_reward"] == {"currency": "Gem", "amount": 210}
    assert data["reset_hour"] == 5
    assert "6`" in text and "210" in text and "5 点" in text, "文档里的 6 / 210 / 5 点与表不符"


def test_chest_claim_criteria_match_graph():
    """宝箱三件套：6/6、210、亮黄计数下限。"""
    text, graph = _doc(), _graph()
    count = graph["daily_claim.spec.chest_claimable"]["recognition"]["param"]["custom_recognition_param"]["count"]
    assert count == 3000
    assert "3000 px" in text, f"文档的黄色计数下限与图里的 {count} 不一致"
    progress = graph["daily_claim.spec.progress_full"]["recognition"]["param"]["custom_recognition_param"]
    assert "6/6" in text and progress["expected"] == ["6/6"]
    reward = graph["daily_claim.spec.reward_210"]["recognition"]["param"]["custom_recognition_param"]
    assert "210" in text and reward["expected"] == ["210"]
    hsv = graph["daily_claim.spec.chest_claimable"]["recognition"]["param"]["custom_recognition_param"]
    assert "[18,120,150]–[40,255,255]" in _flat(text), "文档里的 HSV 区间与图不符"
    assert hsv["lower"] == [[18, 120, 150]] and hsv["upper"] == [[40, 255, 255]]


def test_advance_wordlist_is_narrow_in_both_places():
    """未知页兜底只认「继续」：文档承诺的词表就是图里的词表。"""
    text, graph = _doc(), _graph()
    words = graph["daily_claim.advance"]["recognition"]["param"]["custom_recognition_param"]["words"]
    assert words == ["继续"]
    assert "只认「继续」" in text
    assert "前往购买" in text, "文档要写明付费文案由 core 黑名单挡下"
    for risky in ("领取", "确定", "确认", "下一步"):
        assert f"「{risky}」" not in graph["daily_claim.advance"]["recognition"]["param"]["custom_recognition_param"]["words"]


def _flat(text: str) -> str:
    """去掉所有空白后再比：文档排版会插空格，数值本身才是一致性判据。"""
    return text.replace(" ", "").replace("\u3000", "")


def test_entry_and_layout_values_documented():
    """两大厅入口、页签、红礼盒/绿勾阈值：文档写的就是图里跑的。"""
    text, graph = _doc(), _graph()
    entry = graph["daily_claim.任务入口"]["recognition"]["param"]["custom_recognition_param"]
    assert entry["roi"] == [0.75, 0.13, 0.96, 0.21]
    assert "[0.75,0.13,0.96,0.21]" in _flat(text)
    assert "0.90" in text and "0.79" in text

    tab = graph["daily_claim.每日任务页签"]["recognition"]["param"]["custom_recognition_param"]
    assert tab["roi"] == [0.04, 0.60, 0.16, 0.72]
    assert "[0.04,0.60,0.16,0.72]" in _flat(text)

    for node, threshold in (("daily_claim.单条领取", 0.85), ("daily_claim.检查完成", 0.9)):
        param = graph[node]["recognition"]["param"]["custom_recognition_param"]
        assert param["threshold"] == threshold
        assert f"{threshold}" in text


def test_states_the_blind_back_button():
    """回大厅的盲坐标必须写进文档，并在「已知盲点」里说清为什么不收敛。"""
    text, graph = _doc(), _graph()
    point = graph["daily_claim.回大厅"]["action"]["param"]["custom_action_param"]["point"]
    assert point == [0.04, 0.05]
    assert "0.04, 0.05" in text
    assert "已知盲点" in text and "启动链" in text, "盲坐标的取舍理由要写明"


def test_doc_mentions_two_entry_lobbies_without_mode_judgement():
    text = _doc()
    assert "不需要" in text and "判断当前在哪个大厅" in text, "两条入口共用宽 ROI 的结论要写明"
    assert re.search(r"manager_daily", text), "小任务归属另一个插件这件事要写清"
