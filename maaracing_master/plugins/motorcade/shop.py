# -*- coding: utf-8 -*-
"""车队经营 · 经营商店扫卡纯函数层。

四件事，全都不碰导航与点击：

1. **定格子**——局部对比（Sobel 竖边）取贯穿卡高的长边，按卡宽/卡距配成卡片矩形。
   相对判据对整体压暗不变（实测压到 0.35 倍仍同位置同数量）；绝对亮度阈值不行。
2. **读数**——把 `det` 文字块按格归位，格内按纵向序与文本特征判出名称 / 限购 / 价格。
3. **过滤**——越野组、未读全、无限购、读数残缺、已售罄、超出范围、余额不足，逐条留痕。
4. **排序**——屏幕序（先行后列）即目标序，不做价格排序：实测货架本身已按
   「品质降序 + 同品质价格升序」排布。

屏幕事实（货架区、阈值、卡宽卡距、关键词、可选范围）落在
`resources/calibration/shop_scan.json`，本文件不写字面量——校验器扫不到代码里的坐标。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from maaracing_master.core.ocr import OcrBlock

from . import RES_DIR

PARAMS_FILE = RES_DIR / "calibration" / "shop_scan.json"

_REQUIRED_SECTIONS = ("shelf_zone", "edge", "card", "truncation", "text", "scope", "dialog")

# 各段必须出现的键：少一个，运行时就会在扫卡中途抛 AttributeError，而不是扫卡前报错
_SECTION_DEFAULTS: dict[str, tuple[str, ...]] = {
    "edge": ("std_k", "close_px", "min_run_height_ratio"),
    "card": ("width_ratio", "width_tol", "y_overlap", "row_gap"),
    "truncation": ("short_ratio", "touch_ratio"),
    "text": ("limit_keyword", "skip_words", "quality_words", "quality_order",
             "price_min_digits", "price_max_digits", "name_min_len", "name_center_tol"),
    "dialog": ("name_roi", "limit_roi", "consume_roi", "quantity_roi"),
}
# 必须是正数的键：0 或负数会让判据退化成分母为零或永远不命中
_SECTION_POSITIVE: dict[str, tuple[str, ...]] = {
    "edge": ("std_k", "close_px", "min_run_height_ratio"),
    "card": ("width_ratio", "width_tol", "y_overlap", "row_gap"),
    "truncation": ("short_ratio", "touch_ratio"),
}
# 比例类键的合法区间：越界不会立刻抛错，而是让判据静默失效（y_overlap=1.01 直接把
# 真机夹具从 10 格变成 0 格），所以要在加载处挡住。
_SECTION_RANGES: dict[str, dict[str, tuple[float, float]]] = {
    "edge": {"min_run_height_ratio": (0.01, 1.0)},
    "card": {"width_ratio": (0.01, 1.0), "width_tol": (0.0, 0.5),
             "y_overlap": (0.01, 1.0), "row_gap": (0.001, 1.0)},
    "truncation": {"short_ratio": (0.01, 1.0), "touch_ratio": (0.0, 0.05)},
}

_LIMIT_FULL_RE = re.compile(r"(\d+)\s*/\s*(\d+)")
_DISCOUNT_RE = re.compile(r"^[\d.．]+\s*折$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 跳过原因：日志、汇总与测试共用同一套词，避免各处自造同义语
SKIP_SKIP_WORD = "越野组"
SKIP_TRUNCATED = "未读全"
SKIP_UNCONFIRMED = "读数未确认"
SKIP_NO_LIMIT = "无限购"
SKIP_UNREADABLE = "读数残缺"
SKIP_SOLD_OUT = "已售罄"
SKIP_OUT_OF_SCOPE = "超出范围"
# 余额不足只由「购买弹窗的消耗 vs 余额」判定，货架价格不参与（实测会误读成 10 倍）
SKIP_NO_FUNDS = "余额不足"


@dataclass(frozen=True)
class Cell:
    """一个卡位：整帧归一化矩形 + 行/列序号 + 是否被视口截断。"""

    row: int
    col: int
    rect: tuple[float, float, float, float]
    truncated: bool = False

    @property
    def center(self) -> tuple[float, float]:
        x1, y1, x2, y2 = self.rect
        return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)


@dataclass(frozen=True)
class ShopItem:
    """一格读出来的商品。

    `has_limit_row=False` 有两种可能：**真的无限购**，或**限购行没读出来**。二者用
    `unconfirmed` 区分——真无限购卡的名称会因为没有限购行而整体下移，没下移就是漏读。
    阈值刻意偏小：把真无限购卡误判成漏读只会多重扫一次，反向会静默漏买。
    """

    cell: Cell
    name: str
    quality: str | None
    price: int | None
    bought: int | None
    limit: int | None
    has_limit_row: bool = False
    name_top: float | None = None
    unconfirmed: bool = False

    @property
    def sold_out(self) -> bool:
        return self.bought is not None and self.limit is not None and self.bought >= self.limit

    @property
    def remaining(self) -> int | None:
        if self.bought is None or self.limit is None:
            return None
        return max(0, self.limit - self.bought)


@dataclass(frozen=True)
class Selection:
    """一轮扫卡的结果：可买候选（屏幕序）+ 跳过原因汇总 + 守卫用的计数。

    `uncertain` 是**收尾判据**用的：可能落在当前购买范围内、但这一帧没读明白的卡数
    （未读全 / 读数未确认 / 限购残缺 / 品质认不出）。它为 0 只说明「没有读明白但可能
    可买的卡」，候选为空且它为 0 才能结论「确实没货」；只看候选是不是空会漏判。
    `cells` / `limit_rows` 用于区分「整页没读到」与「确实没货」。
    """

    candidates: list[ShopItem] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    cells: int = 0
    limit_rows: int = 0
    truncated: int = 0
    uncertain: int = 0
    # 全表可见限购卡的剩余总量（越野组与无限购不计）：买后对账比这一项。
    # 有任何一张限购卡读不出剩余量就置 None——宁可报「未核实」也不比一个残缺的总数。
    remaining_total: int | None = None


# --------------------------------------------------------------------------- 参数


def load_scan_params(path: Path | str | None = None) -> dict:
    """读屏幕事实参数并在扫卡前做完自检。

    缺段、坐标写反/越界、阈值非正数一律当场抛——这些错在运行时的表现是「切不出格子」，
    与「这页没货」长得一模一样；放到扫卡场景里就是静默漏买，所以必须在加载处拦。
    """
    p = PARAMS_FILE if path is None else Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    missing = [k for k in _REQUIRED_SECTIONS if k not in data]
    if missing:
        raise KeyError(f"{p.name} 缺字段 {missing}：屏幕事实残缺，拒绝以默认值蒙混")

    zone = data["shelf_zone"]
    if not (isinstance(zone, list) and len(zone) == 4):
        raise ValueError(f"{p.name} 的 shelf_zone 必须是 4 个数：{zone!r}")
    x1, y1, x2, y2 = (float(v) for v in zone)
    if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
        raise ValueError(f"{p.name} 的 shelf_zone 必须满足 0≤左上<右下≤1（现为 {zone!r}）")

    for section, default in _SECTION_DEFAULTS.items():
        for key in default:
            if key not in data[section]:
                raise KeyError(f"{p.name} 的 {section}.{key} 缺失")
    for section, keys in _SECTION_POSITIVE.items():
        for key in keys:
            value = float(data[section][key])
            if value <= 0.0:
                raise ValueError(f"{p.name} 的 {section}.{key} 必须为正（现为 {value}）")
    for section, ranges in _SECTION_RANGES.items():
        for key, (low, high) in ranges.items():
            value = float(data[section][key])
            if not low <= value <= high:
                raise ValueError(
                    f"{p.name} 的 {section}.{key} 越界：{value}（应在 {low}~{high}）")
    card = data["card"]
    if float(card["width_tol"]) >= float(card["width_ratio"]):
        raise ValueError(f"{p.name} 的 card.width_tol 必须小于 width_ratio")
    text = data["text"]
    if int(text["price_min_digits"]) > int(text["price_max_digits"]):
        raise ValueError(f"{p.name} 的 text.price_min_digits 不得大于 price_max_digits")
    if int(text["name_min_len"]) < 1:
        raise ValueError(f"{p.name} 的 text.name_min_len 必须 ≥ 1")
    for key, rect in data["dialog"].items():
        if not (isinstance(rect, list) and len(rect) == 4):
            raise ValueError(f"{p.name} 的 dialog.{key} 必须是 4 个数：{rect!r}")
        dx1, dy1, dx2, dy2 = (float(v) for v in rect)
        if not (0.0 <= dx1 < dx2 <= 1.0 and 0.0 <= dy1 < dy2 <= 1.0):
            raise ValueError(f"{p.name} 的 dialog.{key} 必须满足 0≤左上<右下≤1（现为 {rect!r}）")
    return data


# --------------------------------------------------------------------------- 定格子


def _zone_px(zone: Sequence[float], width: int, height: int) -> tuple[int, int, int, int]:
    x1 = max(0, int(float(zone[0]) * width))
    y1 = max(0, int(float(zone[1]) * height))
    x2 = min(width, int(float(zone[2]) * width))
    y2 = min(height, int(float(zone[3]) * height))
    return x1, y1, x2, y2


def _edge_runs(mask: np.ndarray) -> list[tuple[float, float, float]]:
    """连通域 → (x 中心, y 顶, y 底)，只留竖向长边。"""
    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
    runs: list[tuple[float, float, float]] = []
    for i in range(1, count):
        x, y, w, h, _area = stats[i]
        runs.append((x + w / 2.0, float(y), float(y + h)))
    runs.sort()
    return runs


def segment_cells(frame_rgb: np.ndarray, params: dict) -> list[Cell]:
    """按竖边长边切出卡位，返回屏幕序（先行后列）的格子列表。

    定位只依赖「卡片边缘相对背景的局部落差」：阈值取本帧梯度均值 + k×标准差，
    因此整体压暗时阈值同比缩放，边界不漂。没有任何固定坐标。
    """
    height, width = frame_rgb.shape[:2]
    x1, y1, x2, y2 = _zone_px(params["shelf_zone"], width, height)
    crop = frame_rgb[y1:y2, x1:x2]
    ch, cw = crop.shape[:2]
    if ch <= 0 or cw <= 0:
        return []

    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY).astype(np.float32)
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    std = float(gx.std())
    if std <= 0.0:
        return []
    edge = params["edge"]
    thr = float(gx.mean()) + float(edge["std_k"]) * std
    mask = (gx > thr).astype(np.uint8) * 255
    mask = cv2.morphologyEx(
        mask, cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(1, int(edge["close_px"])))),
    )
    min_run = max(5, int(float(edge["min_run_height_ratio"]) * ch))
    mask = cv2.morphologyEx(
        mask, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, min_run)),
    )
    rects = _pair_cells(_edge_runs(mask), cw, params["card"])
    if not rects:
        return []

    short_ratio = float(params["truncation"]["short_ratio"])
    touch_px = float(params["truncation"]["touch_ratio"]) * ch

    rects.sort(key=lambda r: (r[1], r[0]))
    rows: list[list[tuple[float, float, float, float]]] = []
    centers: list[float] = []
    row_gap = float(params["card"]["row_gap"]) * ch
    for rect in rects:
        cy = (rect[1] + rect[3]) / 2.0
        if rows and abs(cy - centers[-1]) <= row_gap:
            rows[-1].append(rect)
        else:
            rows.append([rect])
            centers.append(cy)

    # 截断只可能出现在最后一行（货架自上而下排布）。基准高度取「各完整行的行中位高」的
    # 最大值而不是全体中位数：前序行的竖边可能从卡顶断开，游程偏短会把基准压低，
    # 真正的截断就漏判了。行内取中位是为了让个别被角标打断的游程影响不到整行。
    row_heights = [float(np.median([r[3] - r[1] for r in row])) for row in rows if row]
    ref_h = max(row_heights) if row_heights else 0.0

    cells: list[Cell] = []
    for row_idx, row in enumerate(rows):
        row.sort(key=lambda r: r[0])
        is_last = row_idx == len(rows) - 1
        for col_idx, (rx1, ry1, rx2, ry2) in enumerate(row):
            # 两条证据取并集，缺一条就会漏判：
            # ① 比完整行矮 —— 红底卡下边框检不出，游程会提前结束；
            # ② 卡底贴着画面下缘 **且** 卡顶 + 完整卡高越过了画面 —— 轻度截断时高度差
            #    还在容差内，只有「贴着边缘」才说明是被裁断而不是本来就矮。
            # ② 只用卡顶与基准高，不依赖那条在红底卡上检不出的下边框。
            too_short = (ry2 - ry1) < short_ratio * ref_h
            cut_at_edge = (ch - ry2) <= touch_px and (ry1 + ref_h) > ch
            truncated = is_last and ref_h > 0.0 and (too_short or cut_at_edge)
            cells.append(Cell(
                row=row_idx,
                col=col_idx,
                rect=((x1 + rx1) / width, (y1 + ry1) / height,
                      (x1 + rx2) / width, (y1 + ry2) / height),
                truncated=truncated,
            ))
    return cells


def _pair_cells(runs: list[tuple[float, float, float]], crop_w: int,
                card: dict) -> list[tuple[float, float, float, float]]:
    """把竖边长边配成卡片矩形：左右边距落在卡宽容差内、且纵向重叠足够。"""
    width = float(card["width_ratio"]) * crop_w
    tol = float(card["width_tol"]) * crop_w
    overlap_min = float(card["y_overlap"])
    used: set[int] = set()
    rects: list[tuple[float, float, float, float]] = []
    for i, (xi, yi1, yi2) in enumerate(runs):
        if i in used:
            continue
        for j in range(i + 1, len(runs)):
            if j in used:
                continue
            xj, yj1, yj2 = runs[j]
            dx = xj - xi
            if dx < width - tol:
                continue
            if dx > width + tol:
                break
            span = min(yi2 - yi1, yj2 - yj1)
            inter = min(yi2, yj2) - max(yi1, yj1)
            if span <= 0 or inter / span < overlap_min:
                continue
            rects.append((xi, min(yi1, yj1), xj, max(yi2, yj2)))
            used.update((i, j))
            break
    return rects


# --------------------------------------------------------------------------- 读数


def parse_limit(text: str, params: dict | None = None) -> tuple[int, int] | None:
    """从原始 OCR 串里取「已买 / 上限」。

    必须绕开 `core/text_blocks.normalize_text`——它会把 `/` 抹掉，`0/7` 变成 `07`。
    只接受「关键词之后就是完整数量字段」的形态：`限购：1.0/7`、`0/1 .800` 这类残读
    不允许从中间截出貌似合法的分数，否则残读会被算进剩余量。
    """
    keyword = str((params or {}).get("text", {}).get("limit_keyword", "限购"))
    index = text.find(keyword)
    tail = text[index + len(keyword):] if index >= 0 else text
    tail = tail.strip().lstrip("：:").strip()
    match = _LIMIT_FULL_RE.fullmatch(tail)
    if match is None:
        return None
    bought, limit = int(match.group(1)), int(match.group(2))
    if limit <= 0 or bought > limit:
        return None
    return bought, limit


def parse_price(text: str, params: dict) -> int | None:
    """取单价。位数越界即判不可解析——折扣卡的现价与划线原价会粘成一块（如 `4001600`）。"""
    digits = "".join(ch for ch in text if ch.isdigit())
    text_cfg = params["text"]
    if not (int(text_cfg["price_min_digits"]) <= len(digits) <= int(text_cfg["price_max_digits"])):
        return None
    value = int(digits)
    return value if value > 0 else None


def read_cell(blocks: Sequence[OcrBlock], params: dict) -> dict:
    """格内分类：含「限购」的是限购行，其上方第一块是名称，下方左侧可解析数字是单价。"""
    text_cfg = params["text"]
    keyword = str(text_cfg["limit_keyword"])
    limit_blocks = [b for b in blocks if keyword in b.text]
    limit: tuple[int, int] | None = None
    limit_block: OcrBlock | None = None
    for block in sorted(limit_blocks, key=lambda b: b.rect[1]):
        parsed = parse_limit(block.text, params)
        if parsed is not None:
            limit, limit_block = parsed, block
            break
    if limit_block is None and limit_blocks:
        limit_block = limit_blocks[0]

    name = ""
    name_top: float | None = None
    name_pool = [b for b in blocks if b not in limit_blocks and _looks_like_name(b.text, params)]
    if name_pool:
        top = min(b.rect[1] for b in name_pool)
        picked = min((b for b in name_pool if b.rect[1] <= top + 1e-6), key=lambda b: b.rect[0])
        name, name_top = picked.text, float(picked.rect[1])

    price: int | None = None
    for block in sorted(blocks, key=lambda b: b.rect[0]):
        if block in limit_blocks or block.text == name:
            continue
        parsed_price = parse_price(block.text, params)
        if parsed_price is not None:
            price = parsed_price
            break

    return {
        "name": name,
        "name_top": name_top,
        "limit": limit,
        "price": price,
        "has_limit_row": bool(limit_blocks),
    }


def _looks_like_name(text: str, params: dict) -> bool:
    """名称候选：含汉字、长度达标、不是折扣角标。"""
    stripped = text.strip()
    if len(stripped) < int(params["text"]["name_min_len"]):
        return False
    if not _CJK_RE.search(stripped):
        return False
    return _DISCOUNT_RE.match(stripped) is None


def quality_of(name: str, params: dict) -> str | None:
    """按品质词映射到档位键；越野组等跳过词由过滤阶段先行拦下。"""
    for word, key in params["text"]["quality_words"].items():
        if word in name:
            return str(key)
    return None


def assign_blocks(cells: Sequence[Cell], blocks: Sequence[OcrBlock]) -> dict[int, list[OcrBlock]]:
    """块归格：中心落在格内优先，否则按重叠面积占块面积 ≥ 50% 归属。"""
    grouped: dict[int, list[OcrBlock]] = {i: [] for i in range(len(cells))}
    for block in blocks:
        bx1, by1, bx2, by2 = block.rect
        bcx, bcy = (bx1 + bx2) / 2.0, (by1 + by2) / 2.0
        area = max(1e-9, (bx2 - bx1) * (by2 - by1))
        best_i, best_ratio = -1, 0.0
        for i, cell in enumerate(cells):
            cx1, cy1, cx2, cy2 = cell.rect
            if cx1 <= bcx <= cx2 and cy1 <= bcy <= cy2:
                best_i, best_ratio = i, 1.0
                break
            inter_w = max(0.0, min(bx2, cx2) - max(bx1, cx1))
            inter_h = max(0.0, min(by2, cy2) - max(by1, cy1))
            inter = inter_w * inter_h
            if inter <= 0.0:
                continue
            ratio = inter / area
            if ratio > best_ratio:
                best_i, best_ratio = i, ratio
        if best_i >= 0 and best_ratio >= 0.5:
            grouped[best_i].append(block)
    return grouped


def build_items(cells: Sequence[Cell], blocks: Sequence[OcrBlock], params: dict) -> list[ShopItem]:
    """逐格读数，返回屏幕序（先行后列）的商品列表。

    没有限购行的格子要再分一次：真无限购卡的名称会因为少了那一行而整体下移，
    与同行有限购卡的名称顶部有明显落差；没下移就说明是限购行漏读，标记为未确认。
    """
    grouped = assign_blocks(cells, blocks)
    read: list[tuple[Cell, dict]] = [(cell, read_cell(grouped.get(i, []), params))
                                     for i, cell in enumerate(cells)]

    row_name_tops: dict[int, list[float]] = {}
    for cell, info in read:
        if info["has_limit_row"] and info["name_top"] is not None:
            row_name_tops.setdefault(cell.row, []).append(float(info["name_top"]))
    center_tol = float(params["text"]["name_center_tol"])

    items: list[ShopItem] = []
    for cell, info in read:
        limit: tuple[int, int] | None = info["limit"]
        name = str(info["name"])
        unconfirmed = not name
        if not unconfirmed and not info["has_limit_row"]:
            refs = row_name_tops.get(cell.row, [])
            if info["name_top"] is None or not refs:
                unconfirmed = True
            elif float(info["name_top"]) < float(np.median(refs)) + center_tol:
                unconfirmed = True
        items.append(ShopItem(
            cell=cell,
            name=name,
            quality=quality_of(name, params),
            price=info["price"],
            bought=limit[0] if limit else None,
            limit=limit[1] if limit else None,
            has_limit_row=bool(info["has_limit_row"]),
            name_top=info["name_top"],
            unconfirmed=unconfirmed,
        ))
    items.sort(key=lambda it: (it.cell.row, it.cell.col))
    return items


# --------------------------------------------------------------------------- 过滤与排序


def select_items(items: Sequence[ShopItem], *, scope: str, params: dict) -> Selection:
    """按屏幕序筛出可买候选，并把跳过原因按类计数。

    余额预过滤**不在这里做**：实测压暗后 OCR 会把 `200` 读成 `2000`，按货架价格判
    「买不起」会漏掉买得起的商品。金额判断只认购买弹窗里的「消耗」。
    """
    allowed = set(params["scope"].get(scope, []))
    candidates: list[ShopItem] = []
    skipped: dict[str, int] = {}
    for item in items:
        reason = _skip_reason(item, allowed, params)
        if reason is None:
            candidates.append(item)
        else:
            skipped[reason] = skipped.get(reason, 0) + 1
    return Selection(
        candidates=candidates,
        skipped=skipped,
        cells=len(items),
        limit_rows=sum(1 for it in items if it.has_limit_row),
        truncated=sum(1 for it in items if it.cell.truncated),
        uncertain=sum(1 for it in items if _could_be_buyable(it, allowed, params)),
        remaining_total=_remaining_total(items, params),
    )


def _remaining_total(items: Sequence[ShopItem], params: dict) -> int | None:
    """全表可见限购卡的剩余总量。越野组不参与，任何一张读不全就返回 None。"""
    total = 0
    for item in items:
        if not item.has_limit_row:
            continue
        if any(str(word) in item.name for word in params["text"]["skip_words"]):
            continue
        if item.remaining is None:
            return None
        total += item.remaining
    return total


def _could_be_buyable(item: ShopItem, allowed: set[str], params: dict) -> bool:
    """这张卡是否可能落在当前购买范围内、但这一帧没读明白。

    判据只认「已确认的排除」：跳过词、本轮够不到的截断行、认得出的境外品质、确认
    无限购、已售罄。截断行不算未确认——本轮不滚动，那两格点也点不到，单独用
    `truncated` 计数报出来，否则末行的红底卡会让收尾永远等不到「未确认归零」。
    """
    for word in params["text"]["skip_words"]:
        if str(word) in item.name:
            return False
    if item.cell.truncated:
        return False
    if item.unconfirmed:
        return True
    if not item.has_limit_row:
        return False
    if item.quality is not None and item.quality not in allowed:
        return False
    if item.limit is None or item.bought is None:
        return True
    if item.bought >= item.limit:
        return False
    # 到这里的都是「读全了、在范围内、还有余量」——已经是候选，不算未确认。
    return item.quality is None


def _skip_reason(item: ShopItem, allowed: set[str], params: dict) -> str | None:
    for word in params["text"]["skip_words"]:
        if str(word) in item.name:
            return SKIP_SKIP_WORD
    if item.cell.truncated:
        return SKIP_TRUNCATED
    if item.unconfirmed:
        return SKIP_UNCONFIRMED
    if not item.has_limit_row:
        return SKIP_NO_LIMIT
    if item.limit is None or item.bought is None:
        return SKIP_UNREADABLE
    if item.bought >= item.limit:
        return SKIP_SOLD_OUT
    if item.quality is None or item.quality not in allowed:
        return SKIP_OUT_OF_SCOPE
    return None


def scan(frame_rgb: np.ndarray, blocks: Sequence[OcrBlock], params: dict, *,
         scope: str = "epic_high") -> Selection:
    """一轮完整扫卡：定格子 → 读数 → 过滤。调用方负责取帧与 `det`。"""
    cells = segment_cells(frame_rgb, params)
    return select_items(build_items(cells, blocks, params), scope=scope, params=params)
