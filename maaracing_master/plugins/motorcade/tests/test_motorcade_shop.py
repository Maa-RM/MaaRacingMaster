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


@pytest.mark.parametrize(("text", "state", "bought", "limit"), [
    ("每周限购：0/7", shop.LIMIT_OK, 0, 7),
    ("每周限购:7/7", shop.LIMIT_OK, 7, 7),
    ("限购：0", shop.LIMIT_ZERO, 0, None),          # 上限被角标压掉，但已买 0 必有货
    ("每周限购：0/", shop.LIMIT_ZERO, 0, None),     # 斜杠在、分母被裁掉
    ("每周限购：77", shop.LIMIT_PARTIAL, None, None),  # 斜杠被红底吞掉：可能 7/7 也可能 7/70
    ("每赛季限购：0/1.800", shop.LIMIT_PARTIAL, None, None),
    ("限购：9/3", shop.LIMIT_PARTIAL, None, None),  # 已买大于上限
    ("限购：", shop.LIMIT_NONE, None, None),
    ("没有数字", shop.LIMIT_NONE, None, None),
])
def test_parse_limit_state_separates_zero_from_partial(text, state, bought, limit):
    """「读到 0」「读到完整 x/y」「只读到半个数」必须是三种结论。

    合并成「解析不出就是未知」会让 `限购：0`（上限被压掉、但已买 0 必然有货）也被
    记成未确认，收尾永远等不到归零；反过来把 `77` 当已买 77 会去点一张可能已售罄的卡。
    """
    assert shop.parse_limit_state(text, shop.load_scan_params()) == (state, bought, limit)


def test_split_limit_keyword_and_number_are_joined():
    """OCR 把「限购：」与 `7/7` 拆成两块时，要按同一文本行拼起来再解析。"""
    params = shop.load_scan_params()
    blocks = [
        OcrBlock(text="史诗零件-车架", rect=(0.30, 0.59, 0.45, 0.62)),
        OcrBlock(text="每周限购：", rect=(0.30, 0.63, 0.38, 0.66)),
        OcrBlock(text="7/7", rect=(0.385, 0.631, 0.44, 0.659)),
        OcrBlock(text="4000", rect=(0.30, 0.67, 0.36, 0.70)),
    ]
    info = shop.read_cell(blocks, params)
    assert info["limit_state"] == shop.LIMIT_OK
    assert info["limit"] == (7, 7)
    assert info["price"] == 4000


def test_split_numerator_and_denominator_are_joined_before_falling_back_to_zero():
    """`限购：0/` 与 `70` 被拆开时，必须先拼成 `0/70`，不能先认成「只读到 0」。

    回归锁：先认单块会把 `0/70` 判成上限未知，于是不点「最大」只买 1 张。
    """
    params = shop.load_scan_params()
    blocks = [
        OcrBlock(text="高级零件-车架", rect=(0.30, 0.59, 0.45, 0.62)),
        OcrBlock(text="每周限购：0/", rect=(0.30, 0.63, 0.39, 0.66)),
        OcrBlock(text="70", rect=(0.395, 0.631, 0.44, 0.659)),
    ]
    info = shop.read_cell(blocks, params)
    assert info["limit_state"] == shop.LIMIT_OK
    assert info["limit"] == (0, 70)


def test_limit_unknown_is_reported_and_blocks_the_terminal_state():
    """只读到已买 0：确定有余量，但上限未知 → 不下单、记未知，不许混进 success。"""
    params = _params_for_crop()
    item = shop.ShopItem(
        cell=shop.Cell(0, 0, (0.2, 0.1, 0.4, 0.3)), name="史诗零件-车架", quality="epic",
        price=2000, bought=0, limit=None, has_limit_row=True,
        limit_state=shop.LIMIT_ZERO,
    )
    selection = shop.select_items([item], scope="epic_high", params=params)
    assert selection.candidates == []
    assert selection.skipped == {shop.SKIP_LIMIT_UNKNOWN: 1}
    assert selection.uncertain == 1
    assert selection.verdict == "partial"


def test_number_on_the_next_line_is_not_joined():
    """拼接只认同一行：下一行的价格不能被粘进限购数量。"""
    params = shop.load_scan_params()
    blocks = [
        OcrBlock(text="每周限购：", rect=(0.30, 0.63, 0.38, 0.66)),
        OcrBlock(text="7/7", rect=(0.30, 0.70, 0.36, 0.73)),
    ]
    info = shop.read_cell(blocks, params)
    assert info["limit_state"] == shop.LIMIT_NONE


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
    """回归：行带与列容差都要挡住「画面另一头的字」。

    旧实现按重叠面积归属，两段不相交区间的负宽度相乘会变成「正重叠」，曾把右上角的
    余额块算进左下角的格子；新实现按行带归行、列中心归列，余额块既在行带外也在列
    容差外，两条判据各自独立挡一次。
    """
    params = shop.load_scan_params()
    cells = [shop.Cell(0, 0, (0.2, 0.6, 0.4, 0.95))]
    far_away = OcrBlock(text="1636.04万", rect=(0.89, 0.02, 0.98, 0.06))
    grouped = shop.assign_blocks(cells, [far_away], params)
    assert grouped[0] == []


def test_limit_block_below_the_card_box_still_lands_in_its_cell():
    """框底短于卡片实际底边时，限购行仍按行带归格。

    20261207_103936 收尾帧实测：第二行框底 0.643、限购行中心 0.652，差约 7px；
    旧判据「中心在框内 / 重叠 ≥ 50%」把四张卡的限购行整块丢掉，全部记成未确认。
    """
    params = shop.load_scan_params()
    cells = [
        shop.Cell(0, 0, (0.20, 0.10, 0.40, 0.35)),
        shop.Cell(0, 1, (0.42, 0.10, 0.62, 0.35)),
        shop.Cell(1, 0, (0.20, 0.42, 0.40, 0.64)),
        shop.Cell(1, 1, (0.42, 0.42, 0.62, 0.64)),
    ]
    blocks = [
        OcrBlock(text="史诗零件-车架", rect=(0.22, 0.58, 0.38, 0.62)),
        OcrBlock(text="每周限购：7/7", rect=(0.22, 0.645, 0.38, 0.675)),
        OcrBlock(text="4000", rect=(0.22, 0.67, 0.30, 0.70)),
    ]
    grouped = shop.assign_blocks(cells, blocks, params)
    assert [b.text for b in grouped[2]] == ["史诗零件-车架", "每周限购：7/7", "4000"]
    assert grouped[0] == [] and grouped[1] == [] and grouped[3] == []


def test_short_card_box_from_discount_badge_does_not_drop_the_limit_row():
    """折扣角标打断右边竖边、框高只剩完整行 55% 时，限购行照样归格。"""
    params = shop.load_scan_params()
    cells = [
        shop.Cell(0, 0, (0.20, 0.10, 0.40, 0.39)),
        shop.Cell(0, 1, (0.42, 0.10, 0.62, 0.39)),
        shop.Cell(0, 2, (0.64, 0.10, 0.84, 0.33)),   # 角标压断右边竖边 → 框底偏高
        shop.Cell(1, 0, (0.20, 0.41, 0.40, 0.70)),
    ]
    blocks = [
        OcrBlock(text="史诗零件-车架", rect=(0.66, 0.27, 0.82, 0.31)),
        OcrBlock(text="每周限购：7/7", rect=(0.66, 0.32, 0.82, 0.35)),
    ]
    grouped = shop.assign_blocks(cells, blocks, params)
    assert [b.text for b in grouped[2]] == ["史诗零件-车架", "每周限购：7/7"]


def test_row_without_a_consistent_card_top_uses_neighbour_pitch():
    """同行卡顶离散过大时，用最近的可用行卡顶 + 行距外推，块按外推出的行带归行。

    这条用例同时排除另外两条路径，才能证明走的是外推：
    - **原卡框兜底**会漏掉它——块中心 y=0.47 高于该行两张卡各自的框底；
    - **本行卡顶中位**会把行带上界算成 0.477，块落进上一行（`grouped[0]`）。
    只有外推（卡顶 0.10 + 行距 0.38 = 0.48，行带上界 0.457）才把它归到第二行。
    """
    params = shop.load_scan_params()
    cells = [
        shop.Cell(0, 0, (0.20, 0.10, 0.40, 0.40)),
        shop.Cell(0, 1, (0.42, 0.10, 0.62, 0.40)),
        # 第二行：两张卡的框都只剩一小截，卡顶差 0.24 → 这一行没有可信的完整卡
        shop.Cell(1, 0, (0.20, 0.38, 0.40, 0.44)),
        shop.Cell(1, 1, (0.42, 0.62, 0.62, 0.68)),
        shop.Cell(2, 0, (0.20, 0.86, 0.40, 1.00)),
    ]
    blocks = [OcrBlock(text="每周限购：0/70", rect=(0.22, 0.455, 0.38, 0.485))]
    grouped = shop.assign_blocks(cells, blocks, params)
    assert [b.text for b in grouped[2]] == ["每周限购：0/70"]
    assert grouped[0] == [] and grouped[1] == [] and grouped[3] == [] and grouped[4] == []


def test_inconsistent_row_pitch_falls_back_to_card_box():
    """行距彼此不一致（版面不是规则网格）时不外推：块必须落在卡框内才采信。

    要比出两段行距不一致，得有三行可用行。只有两行可用时只有一段行距、无从比对，
    此时照常外推（见 `test_two_usable_rows_still_extrapolate`）。
    """
    params = shop.load_scan_params()
    cells = [
        shop.Cell(0, 0, (0.20, 0.10, 0.40, 0.40)),
        shop.Cell(1, 0, (0.20, 0.38, 0.40, 0.44)),   # 卡顶离散 → 想外推
        shop.Cell(1, 1, (0.42, 0.62, 0.62, 0.68)),
        shop.Cell(2, 0, (0.20, 0.60, 0.40, 0.90)),
        shop.Cell(3, 0, (0.20, 0.80, 0.40, 1.00)),
    ]
    # 可用行 0/2/3 的两段行距折算后是 0.25 与 0.20，差 0.05 > 15% 中位 → 不外推
    blocks = [OcrBlock(text="每周限购：0/70", rect=(0.22, 0.505, 0.38, 0.535))]
    grouped = shop.assign_blocks(cells, blocks, params)
    assert all(not group for group in grouped.values()), "外推不成立时不得凭行带收块"


def test_two_usable_rows_still_extrapolate():
    """只有两行可用时行距无从比对，照常外推——把「能查才查」这条口径锁住。"""
    params = shop.load_scan_params()
    cells = [
        shop.Cell(0, 0, (0.20, 0.10, 0.40, 0.40)),
        shop.Cell(1, 0, (0.20, 0.38, 0.40, 0.44)),
        shop.Cell(1, 1, (0.42, 0.62, 0.62, 0.68)),
        shop.Cell(2, 0, (0.20, 0.86, 0.40, 1.00)),
    ]
    blocks = [OcrBlock(text="每周限购：0/70", rect=(0.22, 0.455, 0.38, 0.485))]
    grouped = shop.assign_blocks(cells, blocks, params)
    assert [b.text for b in grouped[1]] == ["每周限购：0/70"]


def test_untrusted_row_falls_back_to_box_containment_across_all_cells():
    """块中心落在某个卡框内时以卡框为准，不看行带。

    回归锁：坏行的行带用它自己的卡顶中位算，可能把它自己的卡框整个排除在外；
    只按行带会把落在坏行卡框内的块漏到邻行去（实测归到 row0）。
    """
    params = shop.load_scan_params()
    cells = [
        shop.Cell(0, 0, (0.20, 0.10, 0.40, 0.40)),
        shop.Cell(1, 0, (0.20, 0.38, 0.40, 0.44)),
        shop.Cell(1, 1, (0.42, 0.62, 0.62, 0.68)),
        shop.Cell(2, 0, (0.20, 0.60, 0.40, 0.90)),
        shop.Cell(3, 0, (0.20, 0.80, 0.40, 1.00)),
    ]
    # 中心 y=0.405：几何上在 (1,0) 的框内，但该行行带是 [0.4865, 0.5865)，不含它
    inside = OcrBlock(text="每周限购：0/70", rect=(0.22, 0.39, 0.38, 0.42))
    grouped = shop.assign_blocks(cells, [inside], params)
    assert [b.text for b in grouped[1]] == ["每周限购：0/70"], "落在卡框内就必须归这一格"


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

    assert selection.cells == 8, "切出 10 格，只判前两行（第三行是越野配件/已售罄）"
    assert selection.limit_rows == 7          # 8 张判读的卡里有 1 张没有限购行
    assert selection.truncated == 0
    assert selection.uncertain == 0
    assert selection.skipped == {shop.SKIP_NO_LIMIT: 1, shop.SKIP_OUT_OF_SCOPE: 2}
    got = [(c.quality, c.price, c.remaining) for c in selection.candidates]
    assert got == [
        ("epic", 2000, 7), ("epic", 4000, 7), ("epic", 6000, 7),
        ("high", 400, 70), ("high", 1600, 70),
    ], "屏幕序应等于「品质降序 + 同品质价格升序」"


def test_scrolled_fixture_keeps_the_clipped_last_row_out_of_the_judgement():
    """被视口裁切的末行：切得出格子，但不进入判据。

    这一行是越野配件或已售罄，读数又被画面下缘切着（`77` / `0/1.800`），把它算进
    「未知」只会让每一轮收尾都掉进 warning。判的永远是前 `card.judged_rows` 行。
    """
    params = _params_for_crop()
    frame = _load_frame("motorcade_shop_1204_scrolled.png")
    blocks = _load_blocks("motorcade_shop_1204_scrolled.png")
    cells = shop.segment_cells(frame, params)
    items = shop.build_items(cells, blocks, params)

    assert len(cells) == 10, "切格仍覆盖整页"
    assert sum(1 for c in cells if c.truncated) == 2, "末行两格确实被视口截断"
    assert {it.cell.row for it in items} == {0, 1}, "末行不进判据"

    selection = shop.scan(frame, blocks, params, scope="epic_high")
    assert selection.cells == 8
    assert selection.uncertain == 0


def test_sold_out_shelf_reads_the_limits_and_claims_clear_for_the_scope():
    """20261207_103936 收尾帧（已买 7 笔后的货架）：范围内读数干净，收 `clear`。

    这一帧是「本该 success 却被判 warning」的原样复现：第二行框底 0.643 而限购行
    中心 0.652、第一行右卡被 2 折角标压断右边竖边、末行两张低级卡的限购条被画面
    下缘切掉半个字（`220/220` 只剩上半截，OCR 仍拼得出完整数字）。

    末行两格的读数**不采信**（下缘贴住货架下界），但它们的品名读到了「低级」，
    在默认范围内本就不买——所以未确认仍为 0、结论 `clear`。若把范围放到全品质，
    这两格就必须记未知（`partial`）：那时它们是可能可买的卡，而被切掉的数字不足以
    证明已售罄。
    """
    params = shop.load_scan_params()
    frame = _load_frame("motorcade_shop_1207_soldout.jpg")
    blocks = _load_blocks("motorcade_shop_1207_soldout.jpg")

    default_scope = shop.scan(frame, blocks, params, scope="epic_high")
    assert default_scope.cells == 8, "末行两格不进判据"
    assert default_scope.limit_rows == 7, "八格里有七格读到限购行（另一张是无限购）"
    assert default_scope.truncated == 0
    assert default_scope.candidates == []
    assert default_scope.uncertain == 0
    assert default_scope.skipped == {shop.SKIP_NO_LIMIT: 1, shop.SKIP_SKIP_WORD: 2,
                                    shop.SKIP_SOLD_OUT: 5}
    assert default_scope.verdict == "clear"

    everything = shop.scan(frame, blocks, params, scope="all")
    assert everything.uncertain == 0, "末行不判，全品质范围同样收 clear"
    assert everything.verdict == "clear"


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
    assert selection.skipped.get(shop.SKIP_UNREADABLE) == 5


def test_empty_page_vs_unread_page_are_distinguishable():
    """0 候选的守卫输入：切出几格、读到几条限购行、几格读数未确认必须能分开报。"""
    params = _params_for_crop()
    nothing = shop.select_items([], scope="epic", params=params)
    assert (nothing.cells, nothing.limit_rows, nothing.candidates) == (0, 0, [])
    assert nothing.verdict == "blank", "一格都没切出来 = 没读到货架，不是「没货」"

    unreadable = shop.select_items(
        [shop.ShopItem(cell=shop.Cell(0, 0, (0.0, 0.0, 0.1, 0.1)), name="",
                       quality=None, price=None, bought=None, limit=None,
                       has_limit_row=True, unconfirmed=True)],
        scope="epic", params=params,
    )
    assert unreadable.cells == 1 and unreadable.limit_rows == 1
    assert unreadable.uncertain == 1
    assert unreadable.skipped == {shop.SKIP_UNCONFIRMED: 1}
    assert unreadable.verdict == "blank", "一格品名都没读到 = 整页没读到"


def test_verdict_separates_three_terminal_states():
    """终态分流：确实没货 / 有可买但读不全 / 完全没读到，只有后两种配 warning。"""
    params = _params_for_crop()

    clear = shop.select_items(
        [shop.ShopItem(cell=shop.Cell(0, 0, (0.2, 0.1, 0.4, 0.3)), name="史诗零件-车架",
                       quality="epic", price=2000, bought=7, limit=7,
                       has_limit_row=True, limit_state=shop.LIMIT_OK)],
        scope="epic_high", params=params,
    )
    assert (clear.candidates, clear.uncertain, clear.verdict) == ([], 0, "clear")

    partial = shop.select_items(
        [shop.ShopItem(cell=shop.Cell(0, 0, (0.2, 0.1, 0.4, 0.3)), name="史诗零件-车架",
                       quality="epic", price=2000, bought=None, limit=None,
                       has_limit_row=True, limit_state=shop.LIMIT_PARTIAL)],
        scope="epic_high", params=params,
    )
    assert (partial.candidates, partial.uncertain, partial.verdict) == ([], 1, "partial")

    blank = shop.select_items(
        [shop.ShopItem(cell=shop.Cell(0, 0, (0.2, 0.1, 0.4, 0.3)), name="",
                       quality=None, price=None, bought=None, limit=None)],
        scope="epic_high", params=params,
    )
    assert (blank.candidates, blank.verdict) == ([], "blank")
