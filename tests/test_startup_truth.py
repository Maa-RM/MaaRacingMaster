# -*- coding: utf-8 -*-
"""启动链真源的静态闸。

看护四件事：
1. 真源本身能过 truth（引用闭合、rect 归一、分层红线）；
2. 汇聚与确认链的候选顺序：弹窗 → 登录 → 大厅，且四处前缀逐字一致
   （MaaFW 无节点继承，同一份前缀只能重复四遍，漏改一处就是静默丢一条弹窗）；
3. 终点节点有 `_end` 且被引用——成功条件必须是可审计的图结构；
4. 模板都能在 startup/image 里解析，且不与插件模板重名（不会遮蔽插件搜索）。
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from tools.pipeline import truth as ct

REPO = Path(__file__).resolve().parents[1]
STARTUP_DIR = REPO / "maaracing_master" / "core" / "resources" / "startup"
PIPELINE = STARTUP_DIR / "pipeline.json"
IMAGE_DIR = STARTUP_DIR / "image"
CORE_IMAGE_DIR = REPO / "maaracing_master" / "core" / "resources" / "image"

POPUPS = [
    "startup.popup.claim_daily",
    "startup.popup.claim_signin",
    "startup.popup.continue",
    "startup.popup.close_x",
]
LOGIN = "startup.login.engine_start"
CONFIRMS = ["startup.hall.confirm.1", "startup.hall.confirm.2", "startup.hall.confirm.3"]
ANCHORS = ["startup.spec.race_btn", "startup.anchor.hall_race_badge"]


def _graph() -> tuple[dict, dict]:
    return ct.load_graph()


def _startup_nodes(graph: dict, origin: dict) -> dict[str, dict]:
    return {n: d for n, d in graph.items() if STARTUP_DIR in origin[n].parents}


def _templates(node: dict) -> list[str]:
    params = node["recognition"]["param"]
    return list((params.get("custom_recognition_param") or {}).get("templates") or [])


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_truth_passes_checker():
    graph, origin = _graph()
    errors, warns = ct.validate_graph(graph)
    errors += ct.action_checks(graph)
    errors += ct.namespace_checks(graph, origin)
    errors += ct.rect_checks(graph)
    errors += ct.template_fit_checks(graph, origin)
    assert errors == []
    # 只拦「启动链内部」的重复识别。跨模块共享同一核心模板（奖励标题 / 关闭叉 /
    # 返回主页钮）的 WARN 是预期形态——同一物理控件多模块消费，模板真源只有
    # 一份，规格随消费节点内联；启动链只是被共享方时不算它的问题。
    startup_internal = []
    for w in warns:
        if not w.startswith("WARN 重复识别"):
            startup_internal.append(w)
            continue
        holders = ast.literal_eval(w.rsplit("跨锚点: ", 1)[1])
        if all(h.startswith("startup.") for h in holders):
            startup_internal.append(w)
    assert startup_internal == []


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_nodes_are_startup_scoped_and_complete():
    graph, origin = _graph()
    nodes = _startup_nodes(graph, origin)
    assert nodes, "启动链节点未被 truth 发现（发现范围失效？）"
    assert all(n.startswith("startup.") for n in nodes)


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_boot_order_popups_then_login_then_hall():
    graph, _ = _graph()
    nxt = graph["startup.boot"]["next"]
    idx = {name: i for i, name in enumerate(nxt)}
    for p in POPUPS:
        assert p in idx, f"汇聚节点漏了弹窗 {p}"
    assert LOGIN in idx
    assert CONFIRMS[0] in idx
    # 弹窗必须排在登录与大厅之前：弹窗叠在大厅上时大厅锚点仍可能命中
    assert max(idx[p] for p in POPUPS) < idx[LOGIN] < idx[CONFIRMS[0]]


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_confirm_window_keeps_popup_priority():
    """三个确认节点的 next 前缀必须与汇聚节点逐字一致，且各自接到下一个确认。

    这是「确认窗口内弹窗优先规则持续生效」的静态保证：确认链不是只认下一个
    确认节点，弹窗与登录页始终在候选里。
    """
    graph, _ = _graph()
    head = POPUPS + [LOGIN]
    nxt = graph["startup.boot"]["next"]
    assert nxt[:len(head)] == head

    for i, name in enumerate(CONFIRMS):
        seq = graph[name]["next"]
        assert seq[:len(head)] == head, f"{name} 的候选前缀与汇聚节点不一致: {seq[:len(head)]}"
        target = CONFIRMS[i + 1] if i + 1 < len(CONFIRMS) else "startup.done"
        assert seq[-1] == target, f"{name} 的最后一个候选应是 {target}，实际 {seq[-1]}"
        assert graph[name]["on_error"] == ["startup.boot"]


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_end_node_is_referenced_and_marked():
    graph, _ = _graph()
    done = graph["startup.done"]
    assert done.get("attach", {}).get("_end") is True
    assert not done.get("next") and not done.get("on_error")
    assert CONFIRMS[-1] in [
        n for n in graph if "startup.done" in (graph[n].get("next") or [])
    ]


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_restart_prompt_beats_text_fallback():
    """补丁日的重启提示必须先于文字兜底被认出来，且点击与收尾在同一个节点里。

    历史（2026-12-02）：这条提示落进 `startup.advance`——它的白名单里有「确认」，
    提示被当普通推进按钮点掉，进程退出后判基础设施故障。这里锁五件事：

    1. 汇聚候选里它排在兜底门之前；
    2. **兜底门等完 1.2 秒后也先查它**——提示可能在这段延时里才弹出来；
    3. 判据取整句而不是「确认」，且正文与按钮必须**同帧**成立（And + box_index）；
    4. 点击节点自己就是终点（没有 next）：框架点完不再取帧，进程退出不会把收尾
       判成采集断开；
    5. 点完不停顿。
    """
    graph, _ = _graph()
    nxt = graph["startup.boot"]["next"]
    assert nxt.index("startup.restart.confirm") < nxt.index("startup.advance.gate")
    assert graph["startup.advance.gate"]["next"][0] == "startup.restart.confirm", \
        "兜底门延时后才扫下一跳：重启提示必须排在 advance 之前，否则又被「确认」点掉"

    confirm = graph["startup.restart.confirm"]
    ando = confirm["recognition"]["param"]
    assert confirm["recognition"]["type"] == "And"
    assert ando["all_of"] == ["startup.spec.restart_text", "startup.spec.restart_button"]
    assert ando["box_index"] == 1, "落点必须是按钮框，取正文框会点到文字上"
    assert not confirm.get("next"), "点击节点自己就是终点，不能再取一帧走 DirectHit"
    assert confirm["attach"]["_end"] is True

    text = graph["startup.spec.restart_text"]["recognition"]["param"][
        "custom_recognition_param"]
    assert "本次更新需要重启" in text["expected"]
    assert all(w not in ("确认", "确定") for w in text["expected"]), \
        "提示判据用「确认」会把任意弹窗都算进来，认错的后果是关掉正在跑的游戏"
    assert text.get("on_tie") == "abstain"

    button = graph["startup.spec.restart_button"]["recognition"]["param"][
        "custom_recognition_param"]
    assert button["expected"] == ["确认"]
    assert button.get("on_tie") == "abstain"
    for spec in ("startup.spec.restart_text", "startup.spec.restart_button"):
        assert graph[spec]["attach"].get("_anchor_only") is True

    click = confirm["action"]["param"]["custom_action_param"]
    assert click["wait_after_ms"] == 0, "点击后进程 1~2s 就退出，不能带停顿"
    assert confirm["post_delay"] == 0


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_every_node_declares_timing_explicitly():
    """默认值（timeout 20s / delay 200ms / rate_limit 1s）会让链路慢一个数量级，
    所以每个节点都显式写全，防止后续编辑悄悄回落到默认。"""
    graph, origin = _graph()
    for name, node in _startup_nodes(graph, origin).items():
        for key in ("pre_delay", "post_delay", "timeout", "rate_limit"):
            assert key in node, f"{name} 缺 {key}（会静默回落到协议默认值）"


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_templates_resolve_and_do_not_shadow_plugins():
    graph, origin = _graph()
    plugin_images = {p.name for d in ct.PLUGIN_PIPELINE_DIRS
                     for p in (d.parent / "image").glob("*.png")}
    for name, node in _startup_nodes(graph, origin).items():
        for tpl in _templates(node):
            if tpl.startswith("common_"):
                # 通用控件（关闭叉 / 返回箭头）住全局模板目录：跨页跨模块只有这一份，
                # 启动链与模块图都按文件名直接引用，不在这里复制副本。
                assert (CORE_IMAGE_DIR / tpl).is_file(), f"{name} 引用的全局模板不存在: {tpl}"
                continue
            assert (IMAGE_DIR / tpl).is_file(), f"{name} 引用的模板不存在: {tpl}"
            assert tpl.startswith("startup_"), f"启动链模板必须带 startup_ 前缀: {tpl}"
            assert tpl not in plugin_images, f"启动链模板与插件模板重名: {tpl}"


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_hall_anchor_threshold_leaves_room_over_popup_frames():
    """实测：干净大厅帧 0.99、弹窗帧最高 0.83。阈值 0.90 才有分离度。

    大厅判据本身是 And 组合（比赛按钮 + 底栏），阈值住在两个规格节点里。
    """
    graph, _ = _graph()
    for name in ANCHORS:
        th = graph[name]["recognition"]["param"]["custom_recognition_param"]["threshold"]
        assert th >= 0.9, f"{name} 阈值 {th} 低于弹窗帧的最高分，会假命中"


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_login_click_has_no_gamepad_override():
    """登录「引擎启动」是普通点击，不带按键替代参数。

    历史：这里曾写 `gamepad_button: "Y"`，但 MaaRM_Click 的实现从不读该键（永远走
    光标导航 + timeout_s），参数被框架原样吞掉、真机上什么也没变。2026-12-02 删掉
    这个死参，本条随之从「断言 Y」改为「断言不存在」——语义变化，不是为了让红变绿：
    现在写回该键会被 truth.py 第 11 条判未知键。
    """
    graph, _ = _graph()
    action = graph[LOGIN]["action"]["param"]
    assert action["custom_action"] == "MaaRM_Click"
    assert "gamepad_button" not in action["custom_action_param"]
    assert "duration" not in action["custom_action_param"]


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_reward_popup_continue_clicks_bottom_zone():
    """奖励结算页按名引用「奖励」标题规格，点底部「点击屏幕继续」区，不点标题框。"""
    graph, _ = _graph()
    spec = graph["startup.spec.reward_title"]
    assert spec["attach"].get("_anchor_only") is True
    assert spec["action"]["param"] == {}, "规格只判不点：动作必须留空"
    assert _templates(spec) == ["common_popup_reward_title.png"]

    node = graph["startup.popup.continue"]
    assert node["recognition"]["type"] == "Or"
    assert node["recognition"]["param"]["any_of"] == ["startup.spec.reward_title"]
    action = node["action"]["param"]
    assert action["custom_action"] == "MaaRM_Input"
    x, y = action["custom_action_param"]["point"]
    assert 0.45 <= x <= 0.55 and 0.91 <= y <= 0.96, f"落点不在底部继续提示带: {x}, {y}"
    # 其余依赖命中框的弹窗节点保持 MaaRM_Click（正常路径回归）
    assert graph["startup.popup.claim_daily"]["action"]["param"]["custom_action"] == "MaaRM_Click"
    assert graph["startup.popup.close_x"]["action"]["param"]["custom_action"] == "MaaRM_Click"


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_manager_hall_normalization_branch():
    """游戏记住上次在经理大厅时，启动链先归一化回赛车大厅，再走大厅确认。"""
    graph, _ = _graph()
    boot = graph["startup.boot"]["next"]
    assert boot.index("startup.manager_hall.ask") < boot.index("startup.hall.confirm.1")
    assert boot.index("startup.manager_hall.switch") < boot.index("startup.hall.confirm.1")

    ask = graph["startup.manager_hall.ask"]
    assert ask["recognition"]["type"] == "And"
    assert ask["recognition"]["param"]["box_index"] == 1
    assert ask["next"] == ["startup.boot"]

    spec_ask = graph["startup.spec.switch_racer_ask"]["recognition"]["param"][
        "custom_recognition_param"
    ]
    spec_yes = graph["startup.spec.switch_racer_yes"]["recognition"]["param"][
        "custom_recognition_param"
    ]
    assert spec_ask["expected"] == ["是否要切换到赛车手模式呢"]
    assert spec_yes["expected"] == ["切换赛车手模式"]
    assert graph["startup.manager_hall.switch"]["action"]["param"]["custom_action"] == "MaaRM_Click"


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_loading_updating_node_precedes_advance_gate():
    """游戏内资源检查/合并页必须是已知等待态，排在未知页 OCR 兜底之前。"""
    graph, _ = _graph()
    nxt = graph["startup.boot"]["next"]
    assert nxt.index("startup.hall.idle") < nxt.index("startup.loading.updating") < nxt.index(
        "startup.advance.gate"
    )
    node = graph["startup.loading.updating"]
    assert node["action"]["type"] == "DoNothing"
    assert node["next"] == ["startup.boot"]
    assert node["on_error"] == ["startup.boot"]
    assert node["post_delay"] >= 3000, "更新等待页应低频轮询，避免无意义高占用 OCR"
    rec = node["recognition"]["param"]["custom_recognition_param"]
    assert rec["expected"] == ["正在检查资源", "正在合并资源"]
    assert rec["roi"][1] >= 0.88, "ROI 必须落在底部状态带，避开上方轮播小贴士"


@pytest.mark.skipif(not PIPELINE.is_file(), reason="启动链真源不存在")
def test_pipeline_is_valid_json_object():
    data = json.loads(PIPELINE.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and data
