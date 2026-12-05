# -*- coding: utf-8 -*-
"""按真实装配入口验证导航图的装图范围与图闭合。

运行期每个模块只装自己的图与显式公共资源，但 `tools/pipeline/truth.py` 的日常
校验看的是全仓合并图，会掩盖「运行时根本没装、却引用了对方节点」的跨域错误。
本文件不做静态推断：先 monkeypatch `NavGraph.load` 捕获三条真实入口实际提交的
pipeline/image 目录，再用这些**实际文件**做闭合校验。

三条入口：
  - 启动链：`LaunchGameStep._enter_hall` → `StepSession.graph`；
  - 车队：`MotorcadeModule.start`；
  - 极速：`InfiniteDriveModule.start`。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from maaracing_master.core import nav_graph as ng
from maaracing_master.core import template_match as tm
from maaracing_master.core.builtin_steps import LaunchGameStep
from maaracing_master.core.controller import StepSession
from maaracing_master.plugins import infinite_drive, motorcade
from maaracing_master.plugins.infinite_drive import module as infinite_module
from maaracing_master.plugins.motorcade import module as motorcade_module
from tools.pipeline import truth

CORE_RES_DIR = ng.CORE_RES_DIR
STARTUP_PIPELINE = CORE_RES_DIR / "startup" / "pipeline.json"
STARTUP_IMAGE = CORE_RES_DIR / "startup" / "image"
CROSS_DOMAIN_NODE = "infinite_drive.点比赛"
# 实际装图必须带上的启动链规格：前三项由 core.hall_return 按名直驱（图级闭合
# 看不见这条通道），最后一项由三处奖励识别按 Or 引用。
STARTUP_SPECS = (
    "startup.spec.close_x",
    "startup.spec.back",
    "startup.spec.home",
    "startup.spec.reward_title",
)


# ---------------------------------------------------------------------------
# 装配捕获与入口驱动
# ---------------------------------------------------------------------------

class _StubGroup:
    """日志组桩：模块只用到 id / log / end。"""

    id = "g-test"

    def log(self, *_args, **_kwargs) -> None:
        pass

    def end(self, *_args, **_kwargs) -> None:
        pass


class _StubLogger:
    """日志桩：避免真实 logger 在测试机数据目录开组、落盘。"""

    session_token = "test-session"

    def log(self, *_args, **_kwargs) -> None:
        pass

    def group(self, *_args, **_kwargs) -> _StubGroup:
        return _StubGroup()


def fake_ctx() -> SimpleNamespace:
    """入口只需要的最小 ctx：连接/窗口校验通过，无真实窗口与采集器。"""
    return SimpleNamespace(
        connect=lambda: True,
        check_window_aspect=lambda: True,
        bind_tasker=lambda *_args, **_kwargs: None,
        lifecycle=SimpleNamespace(
            running=True,
            sleep=lambda _seconds: True,
            request_stop=lambda: None,
        ),
        capture=SimpleNamespace(
            frame_with_age=lambda: (None, 0, 0, 0.0),
            screenshot=lambda: None,
        ),
    )


class _CapturedJob:
    """Resource.post_pipeline 的作业桩：同步完成且成功。"""

    failed = False

    def wait(self):
        return self


class _CapturingResource:
    """Resource 替身：在真实合并器提交的那一刻读走实际内容。

    生产合并器 `_post_pipeline_merged` 会把多目录复制进临时目录再 post，临时目录
    随即删除。这里在 `post_pipeline()` 边界同步解析，既保留真实合并/冲突判定，
    也拿到 `.jsonc` 与 `default_pipeline.json` 处理后的实际文件集，不再维护第二套
    加载逻辑。
    """

    def __init__(self, sink: list[dict[str, dict]]) -> None:
        self._sink = sink

    def register_custom_recognition(self, *_args, **_kwargs) -> None:
        pass

    def register_custom_action(self, *_args, **_kwargs) -> None:
        pass

    def get_node_data(self, _name):
        return None

    def post_pipeline(self, target):
        root = Path(target)
        docs: dict[str, dict] = {}
        files = [root] if root.is_file() else sorted(root.rglob("*"))
        for path in files:
            if not path.is_file() or path.suffix not in (".json", ".jsonc"):
                continue
            if path.name == "default_pipeline.json":
                continue
            rel = path.name if root.is_file() else path.relative_to(root).as_posix()
            docs[rel] = json.loads(path.read_text(encoding="utf-8-sig"))
        self._sink.append(docs)
        return _CapturedJob()


class _Capture:
    def __init__(self) -> None:
        self.runs: list[tuple[list[Path], list[Path]]] = []
        self.submitted: list[dict[str, dict]] = []


def _instrument_nav(monkeypatch) -> _Capture:
    """保留真实 load（含生产合并/冲突判定），只在 post_pipeline 出入口取证。"""
    capture = _Capture()
    real_load = ng.NavGraph.load

    def recording_load(self) -> bool:
        capture.runs.append((
            [Path(p).resolve() for p in self._pipeline_dirs],
            [Path(p).resolve() for p in self.image_dirs],
        ))
        return real_load(self)

    def fake_run(self, _entry, _reached=None, **_kwargs) -> bool:
        # 真实 run 会先 load；启动链入口不在外部显式 load，这里补齐同一语义。
        if not self._loaded and not self.load():
            self._outcome = "load_failed"
            return False
        self._outcome = "reached"
        return True

    monkeypatch.setattr(ng.NavGraph, "load", recording_load)
    monkeypatch.setattr(ng.NavGraph, "run", fake_run)
    monkeypatch.setattr(ng, "Resource", lambda: _CapturingResource(capture.submitted))
    return capture


def _resolved(*paths: Path) -> list[Path]:
    return [Path(p).resolve() for p in paths]


def _run_startup_entry(monkeypatch, pure_maa) -> _Capture:
    capture = _instrument_nav(monkeypatch)
    step = LaunchGameStep(SimpleNamespace(intent_mode=False))
    session = StepSession(SimpleNamespace(ctx=fake_ctx()), needs=())
    assert step._enter_hall(
        session, 10.0, None,
        lambda _msg, _level="INFO": None,
        cfg={}, allow_restart=False,
    ) is True
    return capture


def _run_motorcade_entry(monkeypatch, pure_maa) -> _Capture:
    capture = _instrument_nav(monkeypatch)
    # 收菜后回大厅是另一条图外流程，与本测试的装配断言无关，桩掉避免真实 probe。
    monkeypatch.setattr(motorcade_module, "return_to_hall", lambda _g, _a: True)
    monkeypatch.setattr(motorcade_module, "logger", _StubLogger())
    module = motorcade_module.MotorcadeModule(fake_ctx())
    assert module.start() is True
    return capture


def _run_infinite_drive_entry(
    monkeypatch, pure_maa,
) -> _Capture:
    capture = _instrument_nav(monkeypatch)
    monkeypatch.setattr(infinite_module, "logger", _StubLogger())
    module = infinite_module.InfiniteDriveModule(fake_ctx())
    # 流程推进不在本测试范围：桩成直接成功，避免真实图任务与驾驶链路。
    monkeypatch.setattr(module, "_run_flow", lambda _index: True)
    assert module.start() is True
    return capture


# ---------------------------------------------------------------------------
# 按捕获范围做闭合校验
# ---------------------------------------------------------------------------

def _read_captured_graph(docs: dict[str, dict]) -> dict:
    """把 post_pipeline 实际收到的文件合并成与运行期一致的节点图。"""
    graph: dict = {}
    for doc in docs.values():
        for name, node in doc.items():
            if isinstance(name, str) and not name.startswith("$"):
                graph[name] = node
    return graph
    return graph


def _assert_closure(docs: dict[str, dict]) -> None:
    errors, _warns = truth.validate_graph(_read_captured_graph(docs))
    assert errors == [], "按实际装图范围的图闭合校验失败：\n" + "\n".join(errors)


def _assert_startup_specs(docs: dict[str, dict]) -> None:
    """把「按名直驱」的规格回读到装载边界：缺了就在装配处报出，不等运行期静默未命中。"""
    graph = _read_captured_graph(docs)
    missing = [name for name in STARTUP_SPECS if name not in graph]
    assert not missing, f"实际装图缺少启动链规格：{missing}"


# ---------------------------------------------------------------------------
# 1/2. 三条入口的有序装配 + 按捕获范围闭合
# ---------------------------------------------------------------------------

def test_startup_entry_assembly_and_closure(monkeypatch, pure_maa) -> None:
    capture = _run_startup_entry(monkeypatch, pure_maa)
    pipeline, images = capture.runs[-1]
    assert pipeline == _resolved(CORE_RES_DIR / "pipeline", STARTUP_PIPELINE)
    assert images == _resolved(CORE_RES_DIR / "image", STARTUP_IMAGE)
    _assert_closure(capture.submitted[-1])
    _assert_startup_specs(capture.submitted[-1])


def test_motorcade_entry_assembly_and_closure(monkeypatch, pure_maa) -> None:
    capture = _run_motorcade_entry(monkeypatch, pure_maa)
    pipeline, images = capture.runs[-1]
    assert pipeline == _resolved(
        CORE_RES_DIR / "pipeline",
        motorcade.RES_DIR / "pipeline",
        STARTUP_PIPELINE,
    )
    assert images == _resolved(
        CORE_RES_DIR / "image",
        motorcade.RES_DIR / "image",
        STARTUP_IMAGE,
    )
    _assert_closure(capture.submitted[-1])
    _assert_startup_specs(capture.submitted[-1])


def test_infinite_drive_entry_assembly_and_closure(monkeypatch, pure_maa) -> None:
    capture = _run_infinite_drive_entry(monkeypatch, pure_maa)
    pipeline, images = capture.runs[-1]
    assert pipeline == _resolved(
        CORE_RES_DIR / "pipeline",
        infinite_drive.PIPELINE_DIR,
        STARTUP_PIPELINE,
    )
    assert images == _resolved(
        CORE_RES_DIR / "image",
        infinite_drive.IMAGE_DIR,
        STARTUP_IMAGE,
    )
    _assert_closure(capture.submitted[-1])
    _assert_startup_specs(capture.submitted[-1])


# ---------------------------------------------------------------------------
# 3. 跨域引用只在「装了对方的图」里闭合，在本图必须报悬空
# ---------------------------------------------------------------------------

def _motorcade_graph(monkeypatch, pure_maa) -> dict:
    capture = _run_motorcade_entry(monkeypatch, pure_maa)
    return _read_captured_graph(capture.submitted[-1])


def _first_routed_motorcade_node(graph: dict) -> str:
    for name in sorted(graph):
        node = graph[name]
        if not name.startswith("motorcade.") or not isinstance(node, dict):
            continue
        if node.get("next") and not (node.get("attach") or {}).get("_anchor_only"):
            return name
    raise AssertionError("车队捕获图里找不到带 next 的节点")


def _first_motorcade_node_with_recognition(graph: dict) -> str:
    for name in sorted(graph):
        node = graph[name]
        if not name.startswith("motorcade.") or not isinstance(node, dict):
            continue
        if isinstance(node.get("recognition"), dict) \
                and not (node.get("attach") or {}).get("_anchor_only"):
            return name
    raise AssertionError("车队捕获图里找不到带 recognition 的节点")


def test_cross_domain_next_is_dangling_in_motorcade_graph(monkeypatch, pure_maa) -> None:
    graph = _motorcade_graph(monkeypatch, pure_maa)
    node_name = _first_routed_motorcade_node(graph)
    mutated = copy.deepcopy(graph)
    mutated[node_name]["next"] = [CROSS_DOMAIN_NODE]

    errors, _warns = truth.validate_graph(mutated)
    assert any("悬空" in e and CROSS_DOMAIN_NODE in e for e in errors), (
        f"{node_name} 指向 {CROSS_DOMAIN_NODE} 应报悬空，实际：{errors}")


def test_cross_domain_and_or_is_dangling_in_motorcade_graph(
    monkeypatch, pure_maa,
) -> None:
    graph = _motorcade_graph(monkeypatch, pure_maa)
    node_name = _first_motorcade_node_with_recognition(graph)
    mutated = copy.deepcopy(graph)
    mutated[node_name]["recognition"] = {
        "type": "Or",
        "param": {"any_of": [CROSS_DOMAIN_NODE]},
    }

    errors, _warns = truth.validate_graph(mutated)
    assert any("And/Or 子项悬空引用" in e and CROSS_DOMAIN_NODE in e for e in errors), (
        f"{node_name} 的 Or 子项引用 {CROSS_DOMAIN_NODE} 应报悬空，实际：{errors}")


# ---------------------------------------------------------------------------
# 4. 模板搜索顺序：先命中先用（目录顺序来自第 1 条捕获断言）
# ---------------------------------------------------------------------------

def _checker() -> np.ndarray:
    """带纹理的棋盘小模板；纯色块方差为零，NCC 会给出无意义的高分。"""
    tile = np.zeros((10, 20, 3), np.uint8)
    for r in range(2):
        for c in range(4):
            tile[r * 5:(r + 1) * 5, c * 5:(c + 1) * 5] = (
                (255, 40, 40) if (r + c) % 2 == 0 else (30, 30, 200))
    return tile


def _write_png(path: Path, rgb: np.ndarray) -> None:
    assert cv2.imwrite(str(path), cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))


def test_template_search_order_prefers_first_image_dir(tmp_path, monkeypatch) -> None:
    core_dir = tmp_path / "core"
    plugin_dir = tmp_path / "plugin"
    core_dir.mkdir()
    plugin_dir.mkdir()
    core_patch = _checker()
    # 同名但内容不同：只有按目录顺序先选中的 core 版本能命中帧里的 core 图案。
    rng = np.random.default_rng(0)
    plugin_patch = rng.integers(0, 256, (10, 20, 3), dtype=np.uint8)
    _write_png(core_dir / "same_name.png", core_patch)
    _write_png(plugin_dir / "same_name.png", plugin_patch)

    monkeypatch.setattr(tm, "_cache", {})
    frame = np.zeros((80, 120, 3), np.uint8)
    frame[20:30, 40:60] = core_patch

    box, score, hit_name = tm.find_any_cs(
        frame, ["same_name.png"], [core_dir, plugin_dir], threshold=0.9)

    assert hit_name == "same_name.png"
    assert box == (40, 20, 60, 30)
    assert score >= 0.99

    # 只有 core 版本能命中：单独用插件目录时同一帧不应命中。
    monkeypatch.setattr(tm, "_cache", {})
    miss_box, _miss_score, miss_name = tm.find_any_cs(
        frame, ["same_name.png"], [plugin_dir], threshold=0.9)
    assert miss_box is None and miss_name == ""


# ---------------------------------------------------------------------------
# 5. .jsonc 单文件同样被 add_plugin 接受（不改 truth 的解析能力）
# ---------------------------------------------------------------------------

def test_add_plugin_accepts_single_jsonc_file(monkeypatch, pure_maa, tmp_path) -> None:
    capture = _instrument_nav(monkeypatch)
    pipeline_file = tmp_path / "extra.jsonc"
    pipeline_file.write_text(
        '{"extra.node": {"recognition": {"type": "DirectHit"}}}', encoding="utf-8")
    image_dir = tmp_path / "image"
    image_dir.mkdir()

    graph = ng.NavGraph(fake_ctx())
    graph.add_plugin(pipeline_file, image_dir)
    assert graph.load() is True

    assert Path(pipeline_file) in graph._pipeline_dirs
    assert Path(image_dir) in graph.image_dirs
    assert "extra.node" in _read_captured_graph(capture.submitted[-1])
    assert any("extra.jsonc" in docs for docs in capture.submitted)


def test_same_relative_filename_across_sources_is_rejected(
    monkeypatch, pure_maa, tmp_path,
) -> None:
    """生产合并器拒绝同相对名的两份真源；测试必须吃到同一份判定。"""
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "collision.json").write_text(
        '{"a.node": {"recognition": {"type": "DirectHit"}}}', encoding="utf-8")
    (b / "collision.json").write_text(
        '{"b.node": {"recognition": {"type": "DirectHit"}}}', encoding="utf-8")

    capture = _instrument_nav(monkeypatch)
    graph = ng.NavGraph(fake_ctx())
    graph.add_plugin(a, tmp_path / "img-a")
    graph.add_plugin(b, tmp_path / "img-b")

    assert graph.load() is False, "同相对名真源必须按生产规则拒绝装图"
    assert capture.submitted == [], "冲突应在提交 post_pipeline 之前拦下"
