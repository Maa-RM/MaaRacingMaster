# -*- coding: utf-8 -*-
"""通用推进器的判定规则（`core/advance.py`）。

看护的是**误点防护**，不是识别率：这些筛子一旦退化成「有字就点」，后果是自动流程
去点购买、分享、退出之类的按钮。所以每条筛子都要有一条红得起来的用例。

识别率本身由真机帧验证（2026-11-12 赛季弹窗七帧），不在此处伪造。
"""
from __future__ import annotations

from maaracing_master.core.advance import (
    DEFAULT_BLOCKLIST,
    DEFAULT_WORDS,
    DEFAULT_ZONE,
    MAX_TEXT_CHARS,
    MIN_TEXT_AREA,
    normalize_text,
    pick_block,
)
from maaracing_master.core.ocr import OcrBlock


def _block(text, rect):
    return OcrBlock(text=text, rect=rect)


def _pick(blocks, **kw):
    args = dict(words=DEFAULT_WORDS, blocklist=DEFAULT_BLOCKLIST,
                zone=DEFAULT_ZONE, max_chars=MAX_TEXT_CHARS, min_area=MIN_TEXT_AREA)
    args.update(kw)
    return pick_block(blocks, **args)


def test_normalize_strips_spaces_and_punctuation():
    assert normalize_text("继 续") == "继续"
    assert normalize_text("继续。") == "继续"
    assert normalize_text(" 点击屏幕继续 ") == "点击屏幕继续"


def test_hits_whitelist_word_lower_half():
    blocks = [_block("继续", (0.85, 0.90, 0.92, 0.95))]
    hit = _pick(blocks)
    assert hit is not None
    assert hit[0].text == "继续"


def test_blocklist_wins_over_whitelist():
    # 「确认购买」同时含白名单「确认」与黑名单「购买」——必须先被黑名单淘汰
    blocks = [_block("确认购买", (0.6, 0.8, 0.8, 0.86))]
    assert _pick(blocks) is None


def test_long_paragraph_is_not_clicked():
    long_text = "点击继续以进入下一赛季并领取全部奖励"
    assert len(long_text) > MAX_TEXT_CHARS
    assert _pick([_block(long_text, (0.3, 0.6, 0.7, 0.65))]) is None


def test_top_hud_is_out_of_zone():
    # 顶部 HUD 的「领取」不在下半屏，不得成为候选（否则大厅上会误点任务入口）
    blocks = [_block("领取", (0.75, 0.10, 0.80, 0.14))]
    assert _pick(blocks) is None


def test_word_order_beats_area():
    small = _block("继续", (0.85, 0.90, 0.90, 0.94))
    big = _block("领取奖励", (0.30, 0.60, 0.45, 0.68))
    hit = _pick([big, small])
    assert hit is not None and hit[0].text == "继续"


def test_same_word_prefers_bigger_block():
    small = _block("继续", (0.86, 0.91, 0.88, 0.93))
    big = _block("继续", (0.55, 0.90, 0.70, 0.96))
    hit = _pick([small, big])
    assert hit is not None and hit[0].rect == big.rect


def test_tiny_text_block_ignored():
    tiny = _block("继续", (0.60, 0.90, 0.605, 0.905))   # 面积远小于 min_area
    assert _pick([tiny]) is None


def test_empty_text_ignored():
    assert _pick([_block("   ", (0.5, 0.9, 0.6, 0.95))]) is None

# ---------------------------------------------------------------------------
# 2026-11-30 月卡误点事故后的判据修正
# ---------------------------------------------------------------------------

def test_monthly_card_paid_button_is_vetoed():
    """真实事故帧：两块都含「领取」，付费钮面积更大（0.0052 > 0.0044）。

    旧规则按面积择优会点中「领取并续费」；现在「续费」进黑名单，付费块直接淘汰，
    剩下免费块可以被点——不需要为月卡单写一个节点。
    """
    free = _block("领取奖励", (0.471, 0.679, 0.559, 0.729))
    paid = _block("领取并续费", (0.651, 0.679, 0.758, 0.728))
    hit = _pick([free, paid])
    assert hit is not None and hit[0].text == "领取奖励"


def test_same_rank_different_text_abstains():
    """白名单序相同、文案不同的并列必须弃权，不能靠面积猜。"""
    from maaracing_master.core.advance import decide

    a = _block("领取奖励", (0.47, 0.68, 0.56, 0.73))
    b = _block("领取礼包", (0.65, 0.68, 0.76, 0.73))     # 面积更大，但不是花钱钮
    hit, ambiguous = decide([a, b], words=DEFAULT_WORDS, blocklist=DEFAULT_BLOCKLIST,
                            zone=DEFAULT_ZONE, max_chars=MAX_TEXT_CHARS,
                            min_area=MIN_TEXT_AREA)
    assert hit is None
    assert sorted(ambiguous) == ["领取奖励", "领取礼包"]


def test_team_invite_popup_is_never_advanced():
    """组队邀请弹窗不得被推进器点中。

    回归锁（2026-12-04 真机）：按钮副文案「稍后进入房间」含白名单词「进入」，
    被推进器点中，实际落在「接受」上——陌生人邀请变成了实际入队。
    """
    popup = [
        _block("邀请参加", (0.38, 0.49, 0.47, 0.53)),
        _block("拒绝", (0.33, 0.55, 0.41, 0.60)),
        _block("接受", (0.46, 0.55, 0.54, 0.60)),
        _block("稍后进入房间", (0.46, 0.60, 0.55, 0.63)),
        _block("加入", (0.59, 0.55, 0.66, 0.60)),
    ]
    assert _pick(popup) is None
    assert _pick([_block("稍后进入房间", (0.46, 0.60, 0.55, 0.63))]) is None


def test_race_entry_cta_is_never_advanced():
    """极速入口事故：左列 tab 被顶出时，兜底推进器不得把主 CTA 当成「进入」族点掉。

    对照保留普通「点击屏幕继续」，锁黑名单只拦主 CTA，没有误伤整个推进词族。
    """
    assert _pick([_block("进入拉力赛", (0.45, 0.82, 0.62, 0.90))]) is None
    hit = _pick([_block("点击屏幕继续", (0.35, 0.60, 0.65, 0.68))])
    assert hit is not None and hit[0].text == "点击屏幕继续"


def test_blocklist_covers_high_risk_button_texts():
    """词表覆盖回归：高风险按钮文案来自游戏本地化表，不许靠人记着补词。

    - 花货币族与下注族必须 100% 被黑名单拦下（新版本游戏加了新文案而词表没跟，
      这条会红）；
    - 不可逆族允许一部分不拦，但只能是下面这份固定清单——它们是「放弃 / 替换 /
      上阵 / 撤离」这类状态编辑，风险不是花钱；把它们也拦掉，会让正常流程里的
      放弃确认、方案替换对话走不动。
    """
    import json
    from pathlib import Path

    fixture = json.loads((Path(__file__).parent / "fixtures" /
                          "button_texts_high_risk.json").read_text(encoding="utf-8"))

    def blocked(text: str) -> bool:
        norm = normalize_text(text)
        return any(normalize_text(w) in norm for w in DEFAULT_BLOCKLIST)

    for cat in ("花货币", "下注"):
        missing = [t for t in fixture[cat] if not blocked(t)]
        assert missing == [], f"{cat} 有高风险文案未被词表拦下：{missing}"

    allowed = {
        "上阵", "放弃", "放弃保存", "放弃制造", "放弃改装", "放弃替换", "放弃本轮",
        "放弃远征", "放弃选择", "方案替换", "确认上阵", "确认中断", "确认交换",
        "确认撤离", "确认替换", "确认移除", "装备并替换", "覆盖",
    }
    missing = sorted(t for t in fixture["不可逆"] if not blocked(t))
    assert set(missing) == allowed, f"不可逆族未拦清单变了：{missing}"
