# -*- coding: utf-8 -*-
"""分层红线：退役插件命名空间的冻结护栏。

归档区（`plugins/_archive/`）不参与默认真源扫描，但其命名空间仍属业务层——
core 真源占用或点名这些前缀同样是分层红线违规。本文件锁住这份冻结名单的判定。
"""
from __future__ import annotations

from pathlib import Path

from tools.pipeline import truth as ct


def _fake_core(file_name: str) -> Path:
    return ct.CORE_PIPELINE_DIR / file_name


def test_core_reference_to_retired_namespace_is_flagged():
    graph = {
        "global.hall": {"next": ["treasure.foo.dwell"]},
        "treasure.foo.dwell": {},
    }
    origin = {
        "global.hall": _fake_core("core.json"),
        "treasure.foo.dwell": Path("plugins/_archive/treasure/resources/pipeline/t.json"),
    }
    problems = ct.namespace_checks(graph, origin)
    assert any("引用模块节点" in p for p in problems), problems


def test_core_occupying_retired_namespace_is_flagged():
    graph = {"treasure.hall_dwell": {}}
    origin = {"treasure.hall_dwell": _fake_core("core.json")}
    problems = ct.namespace_checks(graph, origin)
    assert any("占用模块命名空间" in p for p in problems), problems


def test_layering_red_line_covers_every_reference_slot():
    """红线口径 = 一切按名字指人的位置：And/Or 子项与 anchor 对象 value 同样受检。

    只堵 next/on_error 会留后门：公共层可以靠 any_of 借模块的识别定义，
    等于间接点名业务层，而机检一声不响。
    """
    fake = {"global.hall": {
        "recognition": {"type": "Or", "param": {"any_of": ["treasure.sig"]}},
        "anchor": {"出口": "treasure.entry"}}}
    origin = {"global.hall": ct.CORE_PIPELINE_DIR / "hall.json"}
    problems = ct.namespace_checks(fake, origin)
    refs = [p for p in problems if "引用模块节点" in p]
    assert len(refs) == 2, problems


# ---------- 插件身份与节点前缀（manifest.ID 为真源） ----------

def _fake_plugin(root: Path, dirname: str, manifest_text: str) -> Path:
    d = root / dirname
    d.mkdir(parents=True)
    (d / "manifest.py").write_text(manifest_text, encoding="utf-8")
    return d


def test_manifest_id_checks_reject_missing_duplicate_and_public(tmp_path, monkeypatch):
    """ID 缺失、非字面量、重复或占用公共前缀都必须报出具体 manifest。"""
    plugins = tmp_path / "plugins"
    _fake_plugin(plugins, "alpha", "ID = 'startup'\n")
    _fake_plugin(plugins, "beta", "ID = 'dup'\n")
    _fake_plugin(plugins, "gamma", "ID = 'dup'\n")
    _fake_plugin(plugins, "delta", "ID = some_name\n")
    _fake_plugin(plugins, "epsilon", "ID = 'first'\nID = 'second'\n")
    monkeypatch.setattr(ct, "PLUGINS_DIR", plugins)

    problems = ct.manifest_id_checks()
    assert any("公共节点前缀" in p for p in problems), problems
    assert any("重复" in p for p in problems), problems
    assert any("字面量" in p for p in problems), problems
    assert any("epsilon" in p and "唯一" in p for p in problems), \
        f"同一 manifest 两次赋 ID 必须判不可用: {problems}"


def test_plugin_nodes_must_use_manifest_id_prefix(tmp_path, monkeypatch):
    """目录改名但 ID 不变：节点必须仍用 ID 作前缀，目录名不算。"""
    plugin_dir = _fake_plugin(tmp_path / "plugins", "renamed_dir", "ID = 'real_id'\n")
    monkeypatch.setattr(ct, "PLUGIN_IDS", {plugin_dir: "real_id"})
    pipeline = plugin_dir / "resources" / "pipeline" / "a.json"
    graph = {"renamed_dir.hall": {}, "real_id.ok": {}, "real_id": {}}
    origin = {"renamed_dir.hall": pipeline, "real_id.ok": pipeline, "real_id": pipeline}

    problems = ct.plugin_prefix_checks(graph, origin)
    assert any("renamed_dir.hall" in p and "real_id" in p for p in problems), problems
    assert not any("real_id.ok" in p for p in problems), problems
    assert any(p.startswith("real_id（") for p in problems), \
        f"只有 ID、没有节点部分的定义必须报出: {problems}"
