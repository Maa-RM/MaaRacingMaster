# -*- coding: utf-8 -*-
"""Pipeline 校验器的识别引用、动作和纯锚点契约。"""
from __future__ import annotations

from tools.pipeline import truth as ct


def test_and_or_refs_collected_across_forms():
    """and_or_refs 必须同时吃 v2 嵌套、v1 平铺、以及内联子识别里再套一层 And/Or。"""
    v2 = {"recognition": {"type": "Or", "param": {"any_of": [
        "sig.a",
        {"recognition": {"type": "And", "param": {"all_of": ["sig.b"]}}}]}}}
    v1 = {"recognition": "Or", "any_of": ["sig.c"]}
    assert ct.and_or_refs(v2) == ["sig.a", "sig.b"]
    assert ct.and_or_refs(v1) == ["sig.c"]
    assert ct.and_or_refs({"recognition": "DirectHit"}) == []
    # 内联 Custom 参数不是引用，不得被误收
    inline = {"recognition": {"type": "Or", "param": {"any_of": [
        {"recognition": {"type": "Custom", "param": {
            "custom_recognition": "MaaRM_Template",
            "custom_recognition_param": {"templates": ["a.png"]}}}}]}}}
    assert ct.and_or_refs(inline) == []


def test_and_or_dangling_ref_is_error():
    """And/Or 子项写错门牌必须在这里红——框架不拦，运行期只静默失败。"""
    fake = {"入口": {"recognition": {"type": "Or", "param": {"any_of": ["不存在的节点"]}},
                     "next": ["尾"]},
            "尾": {"attach": {"_dwell": True}}}
    errors, _ = ct.validate_graph(fake)
    assert any("And/Or 子项悬空引用" in e for e in errors), errors


def test_anchor_ref_inside_and_or_is_error():
    """`[Anchor]` 出现在 And/Or 子项 = 按字面节点名解析的死引用，必须报并说明原因。"""
    fake = {"设锚": {"recognition": "DirectHit", "anchor": "回", "next": ["借锚"]},
            "借锚": {"recognition": {"type": "Or", "param": {"any_of": ["[Anchor]回"]}}}}
    errors, _ = ct.validate_graph(fake)
    assert any("And/Or 子项悬空引用" in e and "[Anchor]" in e for e in errors), errors


def test_builtin_input_action_is_error():
    """内置输入 action 打在我们的占位控制器上=假成功，v1/v2 两形态都要拦。"""
    errors = ct.action_checks({
        "点一下": {"action": "Click"},
        "按键": {"action": {"type": "ClickKey", "param": {"key_list": [27]}}},
    })
    assert len(errors) == 2, errors
    assert all("假成功" in e for e in errors), errors
    # Custom 与无副作用的内置类型不受影响
    assert ct.action_checks({"正常": {"action": {"type": "Custom", "param": {}}},
                             "停手": {"action": "StopTask"},
                             "什么都不做": {}}) == []


def test_anchor_only_needs_no_route_but_needs_a_referrer():
    """纯锚点：零路由不报「不可达/无出口」，但没人消费就是孤儿真源。

    消费通道两种：图内按名引用；模块按节点名直驱（attach._module_driven 显式声明
    ——图级引用分析看不见模块侧的 post_task 调用，豁免必须落在真源声明上）。"""
    anchored = {"入口": {"attach": {"_entry": True}, "next": ["公共.聊天框"]},
                "公共.聊天框": {"attach": {"_anchor_only": True},
                                 "recognition": "DirectHit"}}
    errors, warns = ct.validate_graph(anchored)
    assert errors == [], errors
    assert warns == [], warns

    orphan = {"入口": {"attach": {"_entry": True}, "next": ["尾"]},
              "尾": {"attach": {"_dwell": True}},
              "公共.聊天框": {"attach": {"_anchor_only": True}, "recognition": "DirectHit"}}
    errors, _ = ct.validate_graph(orphan)
    assert any("孤儿真源" in e for e in errors), errors

    # 模块直驱通道：声明 _module_driven 即视为已被消费
    driven = {"入口": {"attach": {"_entry": True}, "next": ["尾"]},
              "尾": {"attach": {"_dwell": True}},
              "公共.聊天框": {"attach": {"_anchor_only": True, "_module_driven": True},
                               "recognition": "DirectHit"}}
    errors, _ = ct.validate_graph(driven)
    assert errors == [], errors


def test_anchor_only_must_stay_route_free():
    """纯锚点带 next 就不是纯锚点了——搬进通用层时会点名业务层，当场拦。"""
    fake = {"入口": {"attach": {"_entry": True}, "next": ["公共.聊天框"]},
            "公共.聊天框": {"attach": {"_anchor_only": True},
                             "recognition": "DirectHit", "next": ["尾"]},
            "尾": {"attach": {"_dwell": True}}}
    errors, _ = ct.validate_graph(fake)
    assert any("纯锚点必须零路由" in e for e in errors), errors

def test_and_or_inline_child_must_be_node_shaped():
    """内联子项缺 recognition 键会退化成 DirectHit 全屏命中（实测），必须当场拦。"""
    bad = {"门": {"recognition": {"type": "Or", "param": {"any_of": [
        {"type": "Custom", "param": {"custom_recognition": "MaaRM_Template"}}]}}},
        "尾": {"attach": {"_dwell": True}}}
    errs = ct.and_or_shape_checks(bad)
    assert any("缺 `recognition` 键" in e and "DirectHit" in e for e in errs), errs

    good = {"门": {"recognition": {"type": "Or", "param": {"any_of": [
        "规格节点",
        {"recognition": {"type": "Custom", "param": {"custom_recognition": "MaaRM_Template"}}}]}}},
        "尾": {"attach": {"_dwell": True}}}
    assert ct.and_or_shape_checks(good) == []


def test_and_or_inline_child_checked_in_v1_flat_form():
    """v1 平铺（recognition 写字符串、子项在节点顶层）同样要查——MPE 存盘会换形态。"""
    bad = {"门": {"recognition": "Or", "any_of": [{"foo": 1}]},
            "尾": {"attach": {"_dwell": True}}}
    errs = ct.and_or_shape_checks(bad)
    assert len(errs) == 1 and "缺 `recognition` 键" in errs[0], errs


def test_box_index_rejected_on_or_but_allowed_on_and():
    """Or 命中首个子项即停，box_index 不产生效果；And 全部子项都跑，选框才有意义。"""
    or_node = {"门": {"recognition": {"type": "Or", "param": {
        "any_of": ["甲", "乙"], "box_index": 1}}}}
    errs = ct.and_or_shape_checks(or_node)
    assert any("Or 上写了 box_index" in e for e in errs), errs

    and_node = {"门": {"recognition": {"type": "And", "param": {
        "all_of": ["甲", "乙"], "box_index": 1}}}}
    assert ct.and_or_shape_checks(and_node) == []

# ---------------------------------------------------------------------------
# 参数键白名单（拼错即静默失效，框架原样吞掉）
# ---------------------------------------------------------------------------

def _node(reco_param: dict, action_param: dict | None = None) -> dict:
    node = {"recognition": {"type": "Custom", "param": {
        "custom_recognition": "MaaRM_Template", "custom_recognition_param": reco_param}}}
    if action_param is not None:
        node["action"] = {"type": "Custom", "param": {
            "custom_action": "MaaRM_Click", "custom_action_param": action_param}}
    return node


def test_unknown_recognizer_key_is_error():
    """拼错 / 用旧键 / 把 rect 写成 roi，都必须在静态闸这里红。"""
    bad = _node({"rect": [0.1, 0.1, 0.2, 0.2], "templates": ["a.png"], "thresold": 0.9})
    errs = ct.param_key_checks({"节点": bad})
    assert any("thresold" in e and "改了没反应" in e for e in errs), errs


def test_unknown_nested_key_is_error():
    """子对象（guard / arbitration / color_assert / settle）里的键同样要查。"""
    bad = _node({"rect": [0.1, 0.1, 0.2, 0.2], "templates": ["a.png"],
                 "guard": {"templates": ["b.png"], "thresh": 0.8}})
    errs = ct.param_key_checks({"节点": bad})
    assert any("guard" in e and "thresh" in e for e in errs), errs


def test_unknown_action_key_is_error():
    bad = _node({"rect": [0.1, 0.1, 0.2, 0.2], "templates": ["a.png"]},
                {"wait_after_ms": 800, "target": [0.5, 0.5]})
    errs = ct.param_key_checks({"节点": bad})
    assert any("target" in e for e in errs), errs


def test_unregistered_recognizer_is_error():
    """未注册的识别器名等于整段配置没人读——这条比键名拼错更彻底。"""
    node = {"recognition": {"type": "Custom", "param": {
        "custom_recognition": "MaaRM_TemplateV2",
        "custom_recognition_param": {"rect": [0.1, 0.1, 0.2, 0.2], "templates": ["a.png"]}}}}
    errs = ct.param_key_checks({"节点": node})
    assert any("未注册的识别器" in e for e in errs), errs


def test_valid_node_passes_param_key_checks():
    """原本正常的节点不得被误报（回归锁：只测失败例不算修完）。"""
    ok = _node({"mode": "template", "rect": [0.1, 0.1, 0.2, 0.2],
                "templates": ["a.png"], "threshold": 0.9, "colorspace": "gray",
                "guard": {"templates": ["b.png"], "threshold": 0.8},
                "arbitration": {"template_thresholds": {"a.png": 0.9}},
                "mask_cursor": True, "max_occlusion": 0.3},
               {"wait_after_ms": 800,
                "settle": {"templates": ["a.png"], "threshold": 0.8}})
    assert ct.param_key_checks({"节点": ok}) == []


def test_nested_and_or_shape_is_checked():
    """And 内联子项里再包 Or 时，那一层的「缺 recognition」同样是全屏 DirectHit 风险。"""
    bad = {"门": {"recognition": {"type": "And", "param": {"all_of": [
        {"recognition": {"type": "Or", "param": {"any_of": [
            {"type": "Custom", "param": {"custom_recognition": "MaaRM_Template"}}]}}}]}}}}
    errs = ct.and_or_shape_checks(bad)
    assert any("all_of[0]" in e and "缺 `recognition` 键" in e for e in errs), errs

    good = {"门": {"recognition": {"type": "And", "param": {"all_of": [
        {"recognition": {"type": "Or", "param": {"any_of": [
            {"recognition": {"type": "Custom", "param": {
                "custom_recognition": "MaaRM_Template"}}}]}}}]}}}}
    assert ct.and_or_shape_checks(good) == []


def test_nested_and_param_key_is_checked():
    """And.all_of 内联子项的桥参数同样要吃键白名单——只走 Or 会给 And 留后门。"""
    bad = {"门": {"recognition": {"type": "And", "param": {"all_of": [
        {"recognition": {"type": "Custom", "param": {
            "custom_recognition": "MaaRM_Template",
            "custom_recognition_param": {
                "rect": [0.1, 0.1, 0.2, 0.2], "templates": ["a.png"], "thresold": 0.9}}}}]}}}}
    errs = ct.param_key_checks(bad)
    assert any("thresold" in e for e in errs), errs


def test_v1_flat_custom_action_is_read_without_crashing():
    """v1 的 `action: "Custom"` 把参数平铺在节点顶层，读参数时不能对字符串取 .get。"""
    flat = {"recognition": {"type": "Custom", "param": {
        "custom_recognition": "MaaRM_Template",
        "custom_recognition_param": {"rect": [0.1, 0.1, 0.2, 0.2],
                                     "templates": ["a.png"]}}},
        "action": "Custom",
        "custom_action": "MaaRM_Click",
        "custom_action_param": {"wait_after_ms": 800, "target": [0.5, 0.5]}}
    errs = ct.param_key_checks({"节点": flat})
    assert any("target" in e for e in errs), errs

    same_keys_v2 = {"节点": _node({"rect": [0.1, 0.1, 0.2, 0.2], "templates": ["a.png"]},
                                  {"wait_after_ms": 800})}
    assert ct.param_key_checks(same_keys_v2) == []


def test_advance_blocklist_must_not_be_declared_per_node():
    """黑名单真源只有一处：节点自带一份旧词表会整体覆盖默认值（2026-11-30 事故）。"""
    bad = {"节点": {"recognition": {"type": "Custom", "param": {
        "custom_recognition": "MaaRM_Advance",
        "custom_recognition_param": {"blocklist": ["购买"]}}}}}
    errs = ct.advance_blocklist_checks(bad)
    assert any("DEFAULT_BLOCKLIST" in e for e in errs), errs

    ok = {"节点": {"recognition": {"type": "Custom", "param": {
        "custom_recognition": "MaaRM_Advance",
        "custom_recognition_param": {"words": ["继续"]}}}}}
    assert ct.advance_blocklist_checks(ok) == []
