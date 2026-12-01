# -*- coding: utf-8 -*-
"""文字块选择内核（`core/text_blocks.py`）：一份判据，两种并列策略。

两个消费者共用它——未知页兜底要「并列就弃权」，已知文案定位要「并列取大框」。
此前各写一遍，同一屏两块同文案会在两条通路上点不同的块。
"""
from __future__ import annotations

from maaracing_master.core.ocr import OcrBlock
from maaracing_master.core.text_blocks import TIE_ABSTAIN, TIE_BIGGEST, normalize_text, select


def _block(text, rect):
    return OcrBlock(text=text, rect=rect)


def test_normalize_strips_spaces_and_punctuation():
    assert normalize_text("继 续") == "继续"
    assert normalize_text(" 点击屏幕继续。") == "点击屏幕继续"


def test_words_order_beats_area():
    """白名单序优先于面积：靠前的词哪怕框更小也先选。"""
    small = _block("继续", (0.60, 0.90, 0.62, 0.92))
    big = _block("确定", (0.10, 0.80, 0.40, 0.86))
    hit, word, _tied = select([small, big], words=["继续", "确定"])
    assert hit is small and word == "继续"


def test_same_rank_different_text_abstains_or_takes_biggest():
    """并列策略是唯一差别：兜底弃权，文案定位取大框。"""
    a = _block("领取奖励", (0.47, 0.68, 0.56, 0.73))
    b = _block("领取礼包", (0.65, 0.68, 0.76, 0.73))

    hit, _word, tied = select([a, b], words=["领取"], on_tie=TIE_ABSTAIN)
    assert hit is None and sorted(tied) == ["领取奖励", "领取礼包"]

    hit, _word, tied = select([a, b], words=["领取"], on_tie=TIE_BIGGEST)
    assert hit is b and tied == []


def test_same_text_duplicate_takes_biggest_under_both_policies():
    """同文案多块是重复检测，不是语义歧义：两种策略都取大框。"""
    a = _block("继续", (0.86, 0.91, 0.88, 0.93))
    b = _block("继续", (0.55, 0.90, 0.70, 0.96))
    for policy in (TIE_ABSTAIN, TIE_BIGGEST):
        hit, _word, tied = select([a, b], words=["继续"], on_tie=policy)
        assert hit is b and tied == []


def test_filters_apply_before_ranking():
    """黑名单、字数上限、区域、最小面积都是硬筛，任一条不过就不进候选。"""
    blocks = [
        _block("确认购买", (0.60, 0.80, 0.80, 0.86)),              # 黑名单
        _block("点击继续以进入下一赛季并领取全部奖励", (0.30, 0.60, 0.70, 0.65)),  # 超长
        _block("领取", (0.75, 0.10, 0.80, 0.14)),                  # 不在下半屏
        _block("确定", (0.60, 0.90, 0.601, 0.901)),                # 面积过小
    ]
    hit, _word, tied = select(blocks, words=["确认", "继续", "领取", "确定"],
                              blocklist=["购买"], zone=(0.0, 0.45, 1.0, 1.0),
                              max_chars=8, min_area=0.0008)
    assert hit is None and tied == []


def test_empty_words_never_hits():
    """没有识别依据就不命中（调用方空表必须返回 None，而不是随便点一块）。"""
    hit, _word, tied = select([_block("继续", (0.5, 0.9, 0.6, 0.95))], words=[])
    assert hit is None and tied == []
