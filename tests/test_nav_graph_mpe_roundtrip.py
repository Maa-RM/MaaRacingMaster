# -*- coding: utf-8 -*-
"""MPE 保存形态的离线往返：画布元数据不得被加载器改写，缺省补齐只落在真实节点上。

MPE 保存会在文件根写 ``$__mpe_config_<name>``、在节点里写 ``$__mpe_code``（画布坐标）；
加载器补共享默认值时必须跳过这些 ``$`` 前缀条目，否则编辑器元数据会被塞进 timing 字段，
下次在 MPE 里打开就成了脏数据。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from maaracing_master.core import nav_graph as ng

_REPO = Path(__file__).resolve().parents[1]
_MPE_SAMPLE = (
    _REPO
    / "maaracing_master"
    / "plugins"
    / "_archive"
    / "treasure"
    / "resources"
    / "pipeline"
    / "treasure.entry.json"
)

_MPE_DOC = {
    "$__mpe_config_smoke": {
        "$__mpe_code": {
            "type": "pipeline",
            "position": {"x": 0, "y": 0},
            "width": 1200,
            "height": 800,
            "exportConfig": {"type": "separated"},
        },
    },
    "smoke.入口": {
        "$__mpe_code": {"position": {"x": 10, "y": 20}, "focus": False},
        "recognition": "DirectHit",
        "action": "DoNothing",
        "next": ["smoke.退出"],
    },
    "smoke.退出": {
        "$__mpe_code": {"position": {"x": 10, "y": 120}, "focus": False},
        "recognition": "DirectHit",
        "action": "DoNothing",
    },
}

_FIELDS = {"pre_delay": 200, "post_delay": 200, "rate_limit": 1000, "timeout": 20000}


def _write_json(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def test_mpe_root_metadata_untouched_and_node_defaults_filled(tmp_path):
    """文件级画布配置保持原样；节点补上缺省 timing，画布坐标原值保留；二次调用幂等。"""
    sub = tmp_path / "pipeline"
    sub.mkdir()
    _write_json(sub / "smoke.json", _MPE_DOC)
    before_cfg = dict(_MPE_DOC["$__mpe_config_smoke"])

    filled, skipped = ng._fill_pipeline_defaults(sub, _FIELDS)
    assert (filled, skipped) == (2, [])

    after = json.loads((sub / "smoke.json").read_text(encoding="utf-8"))
    assert after["$__mpe_config_smoke"] == before_cfg
    for key in _FIELDS:
        assert key not in after["$__mpe_config_smoke"]
    assert after["smoke.入口"]["pre_delay"] == 200
    assert after["smoke.入口"]["$__mpe_code"]["position"] == {"x": 10, "y": 20}
    assert after["smoke.退出"]["timeout"] == 20000

    # 幂等：第二次不应再补任何节点（不会把默认值重复写或改写显式值）
    assert ng._fill_pipeline_defaults(sub, _FIELDS) == (0, [])


def test_real_mpe_saved_file_roundtrip(tmp_path):
    """拿归档插件的真实 MPE 存盘文件跑一遍：顶层配置块逐字节不受影响。"""
    if not _MPE_SAMPLE.exists():
        pytest.skip("归档样本已清理：真实文件覆盖随归档退役（合成样本用例仍在）")
    dst = tmp_path / "treasure.entry.json"
    shutil.copyfile(_MPE_SAMPLE, dst)
    before = json.loads(dst.read_text(encoding="utf-8-sig"))
    cfg_before = {k: v for k, v in before.items() if k.startswith("$")}
    assert cfg_before, "样本里应至少有一个 $ 前缀的 MPE 配置块"

    filled, skipped = ng._fill_pipeline_defaults(tmp_path, _FIELDS)
    assert skipped == []
    assert filled >= 1

    after = json.loads(dst.read_text(encoding="utf-8"))
    assert {k: v for k, v in after.items() if k.startswith("$")} == cfg_before
    nodes_before = {n: v for n, v in before.items() if not n.startswith("$")}
    for name, node in after.items():
        if name.startswith("$"):
            continue
        before_node = nodes_before[name]
        # 原来带画布坐标的节点，坐标块逐字节保留（加载器只补缺省，不碰 $ 键）
        if "$__mpe_code" in before_node:
            assert node["$__mpe_code"] == before_node["$__mpe_code"]
        for key, val in _FIELDS.items():
            assert key in node
            # 显式值一律不覆盖：缺省才补默认，已有的按原值
            assert node[key] == before_node.get(key, val)
