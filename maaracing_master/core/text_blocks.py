# -*- coding: utf-8 -*-
"""文字块选择：把「候选怎么筛、并列怎么裁」收在一处。

此前这条判据有两份实现——未知页兜底（`advance`）与已知文案定位（`nav_graph`）各写
一遍 `(白名单序, -面积)`，改一处漏一处就会「同一屏两块同样文案，两条通路点不同的块」。
差别其实只有一个：**并列时怎么办**。

- `on_tie="abstain"`：不同文案并列即弃权（未知页兜底用）。宁可这一页过不去，也不能
  猜着点——真机事故就是这么来的：月卡弹窗两块都含「领取」，按面积取大的正好点中付费的。
- `on_tie="biggest"`：取面积更大的一块（已知文案定位用）。调用方已用紧 ROI 保证不串字，
  并列只意味着同一元素的重复检测，取大框更稳。

两种策略都只对「白名单序相同」的候选生效；序不同就按序，不看面积。
"""
from __future__ import annotations

import re
from typing import Any

TIE_ABSTAIN = "abstain"
TIE_BIGGEST = "biggest"

_PUNCT = re.compile(r"[\s，。、,\.:：!！?？\-—_·…（）()\[\]【】\"'“”‘’/\\|]+")


def normalize_text(text: str) -> str:
    """去掉空白与标点，只留实义字。

    OCR 会在汉字之间插空格、把「继续」读成全角带标点的串，比对前必须归一，
    否则「继 续」与「继续」会被当成两个词。
    """
    return _PUNCT.sub("", text or "")


def select(blocks, *, words, blocklist=(), zone=None, max_chars=None,
           min_area=0.0, on_tie: str = TIE_ABSTAIN):
    """筛 → 排序 → 裁并列。返回 (命中块 | None, 命中词, 并列文案列表)。

    blocks 只要求有 `.text` 与 `.rect`（`OcrBlock` 契约）。
    zone 为 None 表示不按位置过滤（调用方已在检测前裁过图）。
    """
    if on_tie not in (TIE_ABSTAIN, TIE_BIGGEST):
        raise ValueError(f"未知的并列策略 {on_tie!r}")
    wanted = [normalize_text(w) for w in words]
    banned = [normalize_text(w) for w in blocklist]
    cands: list[tuple[int, Any, str, float]] = []
    for block in blocks:
        text = normalize_text(block.text)
        if not text:
            continue
        if max_chars is not None and len(text) > max_chars:
            continue
        if any(bad and bad in text for bad in banned):
            continue
        rank = next((i for i, w in enumerate(wanted) if w and w in text), None)
        if rank is None:
            continue
        x1, y1, x2, y2 = block.rect
        if zone is not None and (x1 < zone[0] or y1 < zone[1] or x2 > zone[2] or y2 > zone[3]):
            continue
        area = max(0.0, x2 - x1) * max(0.0, y2 - y1)
        if area < min_area:
            continue
        cands.append((rank, block, wanted[rank], area))

    if not cands:
        return None, "", []
    best_rank = min(c[0] for c in cands)
    top = [c for c in cands if c[0] == best_rank]
    texts = {normalize_text(c[1].text) for c in top}
    if len(top) > 1 and len(texts) > 1 and on_tie == TIE_ABSTAIN:
        return None, "", [normalize_text(c[1].text) for c in top]
    keep = max(top, key=lambda c: c[3])
    return keep[1], keep[2], []
