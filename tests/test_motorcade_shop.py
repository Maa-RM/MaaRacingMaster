# -*- coding: utf-8 -*-
"""经营商店扫卡的纯函数层：定格子 / 读数 / 过滤 / 屏幕序。

两类输入：
- **合成帧**：验证几何算法本身（含整体压暗与末行截断），不依赖任何真机素材；
- **真机裁片 + det 块快照**（`tests/fixtures/motorcade_shop_1204_*`）：验证真实读数与过滤，
  快照是采集时导出的文字块，跑测试不再调 OCR 引擎。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from maaracing_master.core.image_io import read_rgb
from maaracing_master.core.ocr import OcrBlock
from maaracing_master.plugins.motorcade import shop

FIXTURES = Path(__file__).resolve().parent / "fixtures"
BLOCKS_FILE = FIXTURES / "motorcade_shop_1204_blocks.json"


def _params_for_crop() -> dict:
    """裁片等于货架区本身：zone 收成整帧，几何比例不变（卡宽按货架区自身宽度算）。"""
    params = shop.load_scan_params()
    params["shelf_zone"] = [0.0, 0.0, 1.0, 1.0]
    return params


def _load_frame(name: str) -> np.ndarray:
    frame = read_rgb(FIXTURES / name)
    assert frame is not None, f"读不到夹具帧: {name}"
    return frame


def _load_blocks(name: str) -> list[OcrBlock]:
    data = json.loads(BLOCKS_FILE.read_text(encoding="utf-8"))
    return [OcrBlock(text=item["text"], rect=tuple(item["rect"]))
            for item in data["frames"][name]]


def _synthetic_grid(*, clip_last: bool = True) -> np.ndarray:
    """画一张「4 列 × 3 行卡片」的合成帧：卡片浅色填充 + 亮边框。

    `clip_last=True` 时画面在末行中途截断（模拟视口把第三行切掉），否则留足空白。
    """
    width = 960
    card_w, card_h = 190, 210
    gap_x, gap_y = 12, 10
    x0, y0 = 40, 30
    grid_bottom = y0 + 3 * card_h + 2 * gap_y
    height = grid_bottom - 40 if clip_last else grid_bottom + 10
    frame = np.full((height, width, 3), 40, dtype=np.uint8)
    for r in range(3):
        for c in range(4):
            x1 = x0 + c * (card_w + gap_x)
            y1 = y0 + r * (card_h + gap_y)
            y2 = min(height, y1 + card_h)
            if y1 >= height:
                continue
            frame[y1:y2, x1:x1 + card_w] = 200
            frame[y1:min(y2, y1 + 3), x1:x1 + card_w] = 255
            frame[max(y1, y2 - 3):y2, x1:x1 + card_w] = 255
            frame[y1:y2, x1:x1 + 3] = 255
            frame[y1:y2, x1 + card_w - 3:x1 + card_w] = 255
    return frame


# --------------------------------------------------------------------------- 参数


def test_params_load_and_missing_section_raises(tmp_path):
    params = shop.load_scan_params()
    assert params["shelf_zone"] and params["text"]["limit_keyword"] == "限购"

    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"shelf_zone": [0, 0, 1, 1]}), encoding="utf-8")
    with pytest.raises(KeyError):
        shop.load_scan_params(broken)


def test_params_reject_inverted_zone_and_missing_threshold(tmp_path):
    params = shop.load_scan_params()

    inverted = json.loads(json.dumps(params))
    inverted["shelf_zone"] = [1.0, 0.02, 0.24, 0.98]
    bad_zone = tmp_path / "inverted.json"
    bad_zone.write_text(json.dumps(inverted), encoding="utf-8")
    with pytest.raises(ValueError):
        shop.load_scan_params(bad_zone)

    no_std = json.loads(json.dumps(params))
    del no_std["edge"]["std_k"]
    bad_edge = tmp_path / "no_std.json"
    bad_edge.write_text(json.dumps(no_std), encoding="utf-8")
    with pytest.raises(KeyError):
        shop.load_scan_params(bad_edge)

    zero_width = json.loads(json.dumps(params))
    zero_width["card"]["width_ratio"] = 0.0
    bad_card = tmp_path / "zero_width.json"
    bad_card.write_text(json.dumps(zero_width), encoding="utf-8")
    with pytest.raises(ValueError):
        shop.load_scan_params(bad_card)

    bad_overlap = json.loads(json.dumps(params))
    bad_overlap["card"]["y_overlap"] = 1.01        # 越界不会抛错，而是把 10 格扫成 0 格
    bad_overlap_file = tmp_path / "bad_overlap.json"
    bad_overlap_file.write_text(json.dumps(bad_overlap), encoding="utf-8")
    with pytest.raises(ValueError):
        shop.load_scan_params(bad_overlap_file)

    no_touch = json.loads(json.dumps(params))
    del no_touch["truncation"]["touch_ratio"]
    bad_tol = tmp_path / "no_touch.json"
    bad_tol.write_text(json.dumps(no_touch), encoding="utf-8")
    with pytest.raises(KeyError):
        shop.load_scan_params(bad_tol)


# --------------------------------------------------------------------------- 定格子


def test_synthetic_grid_segments_twelve_cells_and_flags_clipped_row():
    params = _params_for_crop()
    cells = shop.segment_cells(_synthetic_grid(), params)

    assert len(cells) == 12
    assert {c.row for c in cells} == {0, 1, 2}
    assert [c.col for c in cells if c.row == 0] == [0, 1, 2, 3]
    assert sum(1 for c in cells if c.truncated) == 4, "被视口切掉的末行四格应全部判截断"


def test_synthetic_grid_without_clipping_flags_nothing():
    params = _params_for_crop()
    cells = shop.segment_cells(_synthetic_grid(clip_last=False), params)
    assert len(cells) == 12
    assert not any(c.truncated for c in cells)


def test_segmentation_survives_global_dimming():
    params = _params_for_crop()
    frame = _synthetic_grid()
    base = shop.segment_cells(frame, params)
    dark = shop.segment_cells((frame.astype(np.float32) * 0.35).astype(np.uint8), params)

    assert len(dark) == len(base)
    for a, b in zip(base, dark, strict=True):
        assert a.row == b.row and a.col == b.col
        assert a.rect == pytest.approx(b.rect, abs=0.01)


def test_truncation_flags_shortened_row_even_if_previous_rows_are_degraded():
    """参考高度取「完整行中位高」的最大值：前序行的竖边偏短不会把基准压低。"""
    params = _params_for_crop()
    frame = _load_frame("motorcade_shop_1204_before.png")[:650]
    cells = shop.segment_cells(frame, params)
    assert cells
    assert any(c.truncated for c in cells if c.row == max(c.row for c in cells)), \
        "画面在末行中途截断时必须判出来"


def test_mild_clip_is_caught_by_predicted_card_bottom():
    """轻度截断（高度差还在容差内）靠「卡顶 + 完整卡高越过区底」补判。

    这条只用卡顶与基准高，不依赖那条在红底卡上检不出的下边框。
    """
    params = _params_for_crop()
    frame = _load_frame("motorcade_shop_1204_before.png")[:669]
    cells = shop.segment_cells(frame, params)
    last_row = [c for c in cells if c.row == max(c.row for c in cells)]
    assert last_row and all(c.truncated for c in last_row)


# --------------------------------------------------------------------------- 文本解析


@pytest.mark.parametrize(("text", "expected"), [
    ("每周限购：0/7", (0, 7)),
    ("每赛季限购：0/1890", (0, 1890)),
    ("每周限购:7/7", (7, 7)),
    ("每周限购：77", None),          # 红底卡吞掉斜杠：判不可解析，不猜
    ("每赛季限购：0/1.800", None),    # 点号残读
    ("限购：1.0/7", None),           # 不允许从残读中截出 0/7
    ("每周限购：0/1 .800", None),     # 数量字段内有空格残片
    ("限购：9/3", None),             # 已买大于上限
    ("没有数字", None),
])
def test_parse_limit(text, expected):
    assert shop.parse_limit(text, shop.load_scan_params()) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("2000", 2000),
    ("©400", 400),
    ("4000", 4000),
    ("©4001600", None),   # 现价与划线原价粘连
    ("200800", None),
    ("X3", None),         # 越野组代币
    ("000", None),
])
def test_parse_price_rejects_glued_and_fragmentary(text, expected):
    assert shop.parse_price(text, shop.load_scan_params()) == expected


# --------------------------------------------------------------------------- 归格与分类


def test_block_outside_every_cell_is_not_assigned():
    """回归：重叠面积必须夹紧到 0——两段不相交区间的负宽度相乘会变成「正重叠」，
    曾把右上角的余额块算进左下角的格子。"""
    cells = [shop.Cell(0, 0, (0.2, 0.6, 0.4, 0.95))]
    far_away = OcrBlock(text="1636.04万", rect=(0.89, 0.02, 0.98, 0.06))
    grouped = shop.assign_blocks(cells, [far_away])
    assert grouped[0] == []


def test_discount_badge_is_not_taken_as_name():
    params = shop.load_scan_params()
    blocks = [
        OcrBlock(text="2.5折", rect=(0.80, 0.10, 0.86, 0.14)),
        OcrBlock(text="史诗零件-车架", rect=(0.75, 0.23, 0.85, 0.27)),
        OcrBlock(text="每周限购：0/7", rect=(0.75, 0.27, 0.85, 0.30)),
        OcrBlock(text="2000", rect=(0.75, 0.30, 0.82, 0.34)),
    ]
    info = shop.read_cell(blocks, params)
    assert info["name"] == "史诗零件-车架"
    assert info["limit"] == (0, 7)
    assert info["price"] == 2000


def _items_by_name(items):
    return {it.name: it for it in items}


def test_missing_limit_row_on_a_normal_card_is_unconfirmed_not_infinite():
    """限购行漏读 ≠ 无限购：真无限购卡的名称会整体下移，没下移就是漏读。"""
    params = _params_for_crop()
    frame = _load_frame("motorcade_shop_1204_before.png")
    blocks = [b for b in _load_blocks("motorcade_shop_1204_before.png")
              if "0/70" not in b.text]           # 抹掉「高级 2.5 折」的限购行
    items = shop.build_items(shop.segment_cells(frame, params), blocks, params)

    by_pos = {(it.cell.row, it.cell.col): it for it in items}
    victim = by_pos[(1, 0)]
    assert victim.has_limit_row is False
    assert victim.unconfirmed is True, "同排其他卡名称更高，说明这一格是限购行漏读"
    genuine = by_pos[(0, 3)]
    assert genuine.has_limit_row is False and genuine.unconfirmed is False, \
        "真无限购卡的名称下移，不能一起算成漏读"


def test_missing_name_is_unconfirmed_not_out_of_scope():
    params = _params_for_crop()
    frame = _load_frame("motorcade_shop_1204_before.png")
    blocks = [b for b in _load_blocks("motorcade_shop_1204_before.png")
              if not (b.text == "高级零件-车架" and b.rect[0] < 0.25)]  # 只抹掉第一列那张
    selection = shop.scan(frame, blocks, params, scope="epic_high")

    assert selection.skipped.get(shop.SKIP_UNCONFIRMED) == 1
    assert selection.skipped.get(shop.SKIP_OUT_OF_SCOPE) == 2, \
        "超出范围只应来自两张低级卡；标题漏读的那张必须记成未确认"
    assert selection.uncertain == 1


# --------------------------------------------------------------------------- 真机裁片


def test_before_fixture_reads_ten_cards_in_screen_order():
    params = _params_for_crop()
    frame = _load_frame("motorcade_shop_1204_before.png")
    blocks = _load_blocks("motorcade_shop_1204_before.png")

    selection = shop.scan(frame, blocks, params, scope="epic_high")

    assert selection.cells == 10
    assert selection.limit_rows == 9          # 10 张卡里有 1 张没有限购行
    assert selection.truncated == 0
    assert selection.uncertain == 0
    assert selection.skipped == {shop.SKIP_NO_LIMIT: 1, shop.SKIP_OUT_OF_SCOPE: 2,
                                shop.SKIP_SKIP_WORD: 2}
    got = [(c.quality, c.price, c.remaining) for c in selection.candidates]
    assert got == [
        ("epic", 2000, 7), ("epic", 4000, 7), ("epic", 6000, 7),
        ("high", 400, 70), ("high", 1600, 70),
    ], "屏幕序应等于「品质降序 + 同品质价格升序」"


def test_scrolled_fixture_marks_last_row_truncated_and_hides_its_limits():
    params = _params_for_crop()
    frame = _load_frame("motorcade_shop_1204_scrolled.png")
    blocks = _load_blocks("motorcade_shop_1204_scrolled.png")
    cells = shop.segment_cells(frame, params)
    items = shop.build_items(cells, blocks, params)

    assert len(cells) == 10
    assert sum(1 for c in cells if c.truncated) == 2, "末行两格都被视口截断"
    red_card = [it for it in items if it.cell.row == 2 and not it.has_limit_row]
    assert red_card, "红底已售罄卡的限购行在视口外，应读不到"


def test_shelf_price_never_decides_purchasability():
    """货架价格只进日志：实测压暗后 OCR 会把 200 读成 2000，按它判买不起会漏买。"""
    params = _params_for_crop()
    misread = shop.ShopItem(
        cell=shop.Cell(0, 0, (0.0, 0.0, 0.1, 0.1)),
        name="低级零件-车架", quality="low", price=2000,
        bought=0, limit=220, has_limit_row=True,
    )
    selection = shop.select_items([misread], scope="all", params=params)
    assert selection.candidates == [misread]


def test_unreadable_limits_keep_the_page_open_for_rescan():
    """限购数字全数残读时，候选为 0 但绝不是「没货」：范围内五张卡都要记成未确认。

    只数 `unconfirmed` 会漏——残读走的是「读数残缺」，所以收尾判据必须数
    「可能可买但没读明白」，而不是某一个具体原因。
    """
    params = _params_for_crop()
    frame = _load_frame("motorcade_shop_1204_before.png")
    blocks = []
    for block in _load_blocks("motorcade_shop_1204_before.png"):
        if "限购" in block.text:
            block = OcrBlock(text=block.text + ".", rect=block.rect)  # 尾部点号 → 不可解析
        blocks.append(block)

    selection = shop.scan(frame, blocks, params, scope="epic_high")
    assert selection.candidates == []
    assert selection.uncertain == 5, "史诗 3 张 + 高级 2 张；低级与越野组是明确排除"
    assert selection.skipped.get(shop.SKIP_UNREADABLE) == 7


def test_truncated_row_is_not_counted_as_uncertain():
    """本轮不滚动，截断行够不到：它单独计数，不能把收尾拖成永远重扫。"""
    params = _params_for_crop()
    frame = _load_frame("motorcade_shop_1204_scrolled.png")
    blocks = _load_blocks("motorcade_shop_1204_scrolled.png")
    selection = shop.scan(frame, blocks, params, scope="epic_high")

    assert selection.truncated == 2
    assert selection.uncertain == 0


def test_empty_page_vs_unread_page_are_distinguishable():
    """0 候选的守卫输入：切出几格、读到几条限购行、几格读数未确认必须能分开报。"""
    params = _params_for_crop()
    nothing = shop.select_items([], scope="epic", params=params)
    assert (nothing.cells, nothing.limit_rows, nothing.candidates) == (0, 0, [])

    unreadable = shop.select_items(
        [shop.ShopItem(cell=shop.Cell(0, 0, (0.0, 0.0, 0.1, 0.1)), name="",
                       quality=None, price=None, bought=None, limit=None,
                       has_limit_row=True, unconfirmed=True)],
        scope="epic", params=params,
    )
    assert unreadable.cells == 1 and unreadable.limit_rows == 1
    assert unreadable.uncertain == 1
    assert unreadable.skipped == {shop.SKIP_UNCONFIRMED: 1}
