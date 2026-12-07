# -*- coding: utf-8 -*-
# ruff: noqa: E501
"""自定义识别/动作桥的参数契约（单一声明表）。

## 这是什么（项目内部术语）

`bridge_contract` = 「桥参数契约表」。桥 = 我们在 MaaFramework 注册的自定义识别器
（`MaaRM_Template` / `MaaRM_Ocr` / `MaaRM_ColorMatch` / `MaaRM_Advance`）与自定义
动作（`MaaRM_Click` / `MaaRM_Input` / `MaaRM_Probe`）。

## 为什么识别件统一走桥、不接入 MaaFW 原生识别器

原生 `TemplateMatch` / `OCR` / `ColorMatch` / `FeatureMatch` 使用像素 `roi`，且不在
`truth.py` 的模板边距闸（`template_fit_checks`）覆盖范围内；混用原生节点会让几何
校验退化成双语义，并使越界或边距不足在闸外静默失效（且项目 Resource 不随框架 OCR 模型）。
因此项目内识别统一走本表声明的 Custom 桥，原生识别器仅作协议对照。

## 为什么只能在这里声明一次

`custom_recognition_param` / `custom_action_param` 对框架是不透明 blob：官方 schema 把
这两个字段定义成 `jsonDefaultObject`（任意 JSON、无 type 约束），框架原样透传、不解析
内部键（官方 `tools/pipeline.schema.json`；官方也不提供 custom 片段的生成器，只提供空槽
`tools/custom.*.schema.json` 与一份手写示例）。所以「参数里能写哪些键」这个契约**只能由
注册方自己维护**，而它一旦与实现漂移，表现就是「校验全绿、真机静默失效」——本仓库最贵的
一类故障。

本表按「代码实际读取的键」声明一次，其余全部由它派生：

- `tools/pipeline/gen_schema.py` 渲染两份编辑器用 JSON Schema；
- `tools/pipeline/truth.py` 的三张参数键白名单（`RECOGNIZER_PARAM_KEYS` /
  `ACTION_PARAM_KEYS` / `NESTED_PARAM_KEYS`）；
- `tests/test_bridge_contract.py` 用 AST 扫描实现源码，保证本表与代码不漂移。

## 零依赖的约束（别破坏）

生产进程与 CI 校验器都要读本模块，所以这里**只允许** `typing` 与标准库，禁止 import
`maa` / `numpy` / `cv2` —— 也不要在模块顶层做任何 IO。

## 改桥参数的流程

1. 改实现（`core/nav_graph.py` 或 `core/advance.py`）；
2. 改本表的键（类型、默认值、必填、文案）；
3. 重跑 `.venv\\Scripts\\python.exe tools/pipeline/gen_schema.py`；
4. 跑 `tools/pipeline/truth.py` 与 `tests/test_bridge_contract.py`。

键的 `kind` 是渲染方言，不是 JSON Schema 的完整复制：只覆盖本仓库实际用到的表达
（rect / point / str / int / num / bool / array / object / value_map / any）。
"""

from __future__ import annotations

from typing import Any

# 归一化矩形：接收端统一按 [x0, y0, x1, y1]、分量 ∈ [0,1] 解释。
_NORMALIZED_RECT_DEF: dict[str, Any] = {
    "title": "归一化矩形",
    "description": "[x0, y0, x1, y1]，各分量 ∈ [0,1]（注意与 MaaFW 像素 roi 区分，本参数为自研识别私有）",
    "kind": "rect",
}

_HSV_RANGE_ITEM: dict[str, Any] = {
    "kind": "array",
    "items": {"kind": "int", "min": 0, "max": 255},
    "min_items": 3,
    "max_items": 4,
}

# 桥的顺序即生成物里段的顺序（也是编辑器提示里的顺序）。
BRIDGES: dict[str, dict[str, Any]] = {
    # ------------------------------------------------------------------ 识别
    "MaaRM_Template": {
        "channel": "recognition",
        "impl_file": "maaracing_master/core/nav_graph.py",
        "impl_class": "TemplateRecognizer",
        "title": "MaaRM_Template 参数",
        "description": "彩色/遮挡感知模板匹配（template_match 唯一引擎的图桥）",
        "keys": {
            "rect": {"kind": "rect", "required": True},
            "templates": {
                "kind": "array",
                "title": "模板图列表",
                "items": {"kind": "str", "pattern": "^.+\\.(png|jpg)$"},
            },
            "threshold": {"kind": "num", "min": 0, "max": 1},
            "arbitration": {
                "kind": "object",
                "title": "多模板仲裁",
                "props": {
                    "template_thresholds": {
                        "kind": "value_map",
                        "desc": (
                            "逐模板独立阈值；现役桥只认这一个子键。"
                            "归档鉴宝真源里的 margin / round_from_template 属退役检测器私有，"
                            "写进现役节点会被 truth.py 判未知键，不要照抄"
                        ),
                        "values": {"kind": "num", "min": 0, "max": 1},
                    },
                },
            },
            "guard": {
                "kind": "object",
                "title": "守卫内联（自包含）",
                "desc": (
                    "内联保险丝：守卫模板命中才允许本节点命中，守卫模板/阈值/区域随节点自带，"
                    "桥不做跨节点查询。只写 guard.templates 而不写 templates 即「固定点」形态——"
                    "识别对象是守卫模板、搜索区取 guard.rect（见 core/nav_graph.py 的 TemplateRecognizer）"
                ),
                "props": {
                    "templates": {
                        "kind": "array",
                        "items": {"kind": "str", "pattern": "^.+\\.(png|jpg)$"},
                        "required": True,
                    },
                    "rect": {"kind": "rect", "required": True},
                    "threshold": {"kind": "num", "min": 0, "max": 1},
                },
            },
            "colorspace": {"kind": "enum", "enum": ["gray", "rgb"]},
            "color_assert": {
                "kind": "object",
                "title": "色相断言",
                "props": {
                    "rect": {"kind": "rect"},
                    # 色相区间是 OpenCV HSV 的 H（0–180 的度数占位，不是归一化坐标），
                    # 不能套 [0,1] 边界；lo>hi 表示跨 180 的环绕区间（见 color_assert_ok）。
                    "hue": {
                        "kind": "point",
                        "min": 0,
                        "max": 180,
                        "desc": (
                            "OpenCV H（0–180，不做 360° 换算）：均值落 [lo,hi] 即通过；"
                            "lo>hi 表示跨 180 环绕（如 [170,10]）"
                        ),
                    },
                },
            },
            "mask_cursor": {"kind": "bool", "desc": "L1 光标掩膜评分"},
            "max_occlusion": {
                "kind": "num",
                "min": 0,
                "max": 1,
                "desc": "L3 挪开重拍阈值",
            },
        },
    },
    "MaaRM_Ocr": {
        "channel": "recognition",
        "impl_file": "maaracing_master/core/nav_graph.py",
        "impl_class": "OcrRecognizer",
        "title": "MaaRM_Ocr 参数",
        "description": (
            "OCR 定位桥：roi 内 det 分块 + 按文案取块（透明底/换肤锚点用）。"
            "roi 必须收紧到目标文字，宽条带会把相邻文字串进同一块"
        ),
        "keys": {
            "expected": {
                "kind": "array",
                "title": "命中文案",
                "desc": "块文本归一化后包含任一即命中，表序优先",
                "items": {"kind": "str", "min_length": 1},
                "min_items": 1,
                "required": True,
            },
            "roi": {"kind": "rect"},
            "min_score": {"kind": "num", "min": 0, "max": 1},
            "on_tie": {
                "kind": "enum",
                "title": "并列策略",
                "desc": (
                    "同序（白名单序）上有多个不同文案同时命中时怎么办。"
                    "biggest = 取面积更大的一块（默认；紧 roi 下并列通常只是同一元素的重复检测）；"
                    "abstain = 弃权不命中（高风险按钮用：宁可这一步过不去也不猜着点，"
                    "月卡事故就是按面积取大正好点中付费按钮）"
                ),
                "enum": ["biggest", "abstain"],
            },
        },
    },
    "MaaRM_ColorMatch": {
        "channel": "recognition",
        "impl_file": "maaracing_master/core/nav_graph.py",
        "impl_class": "ColorMatchRecognizer",
        "title": "MaaRM_ColorMatch 参数",
        "description": (
            "颜色取块桥：HSV 区间内按连通/总数取块（颜色/连通形态语义）。"
            "rect 收紧到目标色块，前景像素数 ≥ count 才命中；多区间成对，掩码取并集"
        ),
        "keys": {
            "rect": {"kind": "rect", "required": True},
            "lower": {
                "kind": "array",
                "title": "HSV 下限",
                "desc": "[h,s,v]（method 40 = OpenCV BGR2HSV，H 0-179）；多区间给出多行",
                "items": _HSV_RANGE_ITEM,
                "min_items": 1,
                "required": True,
            },
            "upper": {
                "kind": "array",
                "title": "HSV 上限",
                "desc": "与 lower 逐行成对",
                "items": _HSV_RANGE_ITEM,
                "min_items": 1,
                "required": True,
            },
            "method": {
                "kind": "int",
                "title": "色彩空间转换码",
                "desc": "直传 cv::cvtColor；40 = COLOR_BGR2HSV（缺省），4 = COLOR_BGR2RGB",
                "min": 0,
            },
            "connected": {
                "kind": "bool",
                "title": "按连通域取块",
                "desc": "true = 取像素数最大的连通块（缺省）；false = 数 roi 全体前景、框为全域包围盒",
            },
            "count": {
                "kind": "int",
                "title": "命中下限（像素数）",
                "desc": "块（connected）或总数（非 connected）≥ count 才算命中；缺省 1",
                "min": 1,
            },
        },
    },
    "MaaRM_Advance": {
        "channel": "recognition",
        "impl_file": "maaracing_master/core/advance.py",
        "impl_class": "AdvanceRecognizer",
        "title": "MaaRM_Advance 参数",
        "description": (
            "文字兜底识别桥：zone 内取文字块，文案命中 words 任一词即命中。"
            "无必填键——节点写 {} 即全部走 core/advance.py 的默认值"
        ),
        "keys": {
            "words": {
                "kind": "array",
                "title": "推进词表",
                "desc": "归一化后包含任一即命中；缺省用 advance.DEFAULT_WORDS",
                "items": {"kind": "str", "min_length": 1},
                "min_items": 1,
            },
            "blocklist": {
                "kind": "array",
                "title": "屏蔽词表（节点层禁写）",
                "desc": (
                    "实现会读（缺省 DEFAULT_BLOCKLIST），但节点自带该键会整体覆盖默认黑名单、"
                    "把新增高风险词条全部失效——truth.py 另有专属闸，节点里见到即红。"
                    "此处仅为契约完整，不要写进节点；要加屏蔽词请改 core/advance.py 的默认表"
                ),
                "items": {"kind": "str", "min_length": 1},
                "min_items": 1,
            },
            "zone": {"kind": "rect"},
            "max_chars": {
                "kind": "int",
                "title": "文案长度上限",
                "desc": "超过该长度的文字块不参与匹配；缺省 8",
                "min": 1,
            },
            "min_area": {
                "kind": "num",
                "title": "文字块面积下限",
                "desc": "归一化面积（占整帧）；缺省 0.0008",
                "min": 0,
                "max": 1,
            },
            "min_score": {
                "kind": "num",
                "title": "OCR 置信度下限",
                "desc": "缺省 0.5",
                "min": 0,
                "max": 1,
            },
        },
    },
    # ------------------------------------------------------------------ 动作
    "MaaRM_Click": {
        "channel": "action",
        "impl_file": "maaracing_master/core/nav_graph.py",
        "impl_class": "ClickAction",
        "title": "MaaRM_Click 参数",
        "description": (
            "手柄光标点击：落点恒为识别命中框中心（见 core/nav_graph.py 的 ClickAction），"
            "没有固定点参数——要按固定点落点请用节点级 target，不要往参数里造键"
        ),
        "keys": {
            "timeout_s": {
                "kind": "num",
                "desc": "手柄光标导航到位等待上限（秒，缺省 20.0）；超时即点击失败并走 on_error",
                "min": 0,
            },
            "wait_after_ms": {
                "kind": "num",
                "desc": "点击后停顿上限（毫秒，缺省 800）。给了 settle 时只作为兜底上限，画面切走即提前返回",
                "min": 0,
            },
            "settle": {
                "kind": "object",
                "desc": (
                    "可选；点击后条件等待的判据规格，与节点 recognition 同源。"
                    "源按钮在 ROI 内认不出来即提前收工，最长不超过 wait_after_ms"
                ),
                "props": {
                    "rect": {
                        "kind": "rect",
                        "desc": "归一化搜索区 [x0,y0,x1,y1]",
                        "required": True,
                    },
                    "templates": {
                        "kind": "array",
                        "desc": "源按钮模板名列表",
                        "items": {"kind": "str"},
                        "required": True,
                    },
                    "threshold": {"kind": "num", "required": True},
                    "colorspace": {"kind": "str"},
                },
            },
        },
    },
    "MaaRM_Input": {
        "channel": "action",
        "impl_file": "maaracing_master/core/nav_graph.py",
        "impl_class": "InputAction",
        "title": "MaaRM_Input 参数",
        "description": (
            "输入原语：归一化固定坐标点（point）、手柄按键（button）或归一化拖拽"
            "（drag，列表滚动），三者必须且只能给一个。实现会再判一次并记 ERROR；"
            "schema 用 oneOf 三分支提前拦住"
        ),
        "keys": {
            "point": {"kind": "point", "desc": "归一化坐标 [x, y]，各分量 ∈ [0,1]"},
            "button": {
                "kind": "str",
                "enum_source": "GAMEPAD_BUTTONS",
                "desc": (
                    "手柄按键名，取值以 core/nav_graph.py 的 GAMEPAD_BUTTONS 为准"
                    "（生成 schema 时从该表现取枚举，不另抄一份）。"
                    "扳机 LT/RT 是模拟量，不在表内"
                ),
            },
            "drag": {
                "kind": "object",
                "desc": (
                    "按下-移动-抬起轨迹，用于列表滚动。from/to 为归一化 [x, y]；"
                    "duration_ms 是按下到抬起总时长（缺省 500，过短会被游戏当成点击）。"
                    "内置 Swipe 在 v4 控制器下全占位，拖拽必须走这条真实输入通道"
                ),
                "props": {
                    "from": {"kind": "point", "required": True},
                    "to": {"kind": "point", "required": True},
                    "duration_ms": {"kind": "num", "min": 50, "max": 3000},
                },
            },
            "timeout_s": {
                "kind": "num",
                "desc": "point 通路的导航到位等待上限（秒，缺省 20.0）；button/drag 通路不读",
                "min": 0,
            },
            "duration": {
                "kind": "num",
                "desc": "button 通路的按住时长（秒，缺省 0.15）；point/drag 通路不读",
                "min": 0,
            },
            "wait_after_ms": {
                "kind": "num",
                "desc": "输入后固定停顿（毫秒，缺省 800），三条通路共用",
                "min": 0,
            },
        },
        # 三选一：`oneOf` 三个分支，各分支要求自己的选择键、并显式禁止另两支的选择键与
        # 专属旋钮。都不给、或同时给多支，都会同时不满足 → 编辑器当场标红。
        "variants": [
            {
                "name": "point 通路（固定坐标，光标导航点击）",
                "required": ["point"],
                "forbidden": ["button", "drag", "duration"],
            },
            {
                "name": "button 通路（按手柄键，不做光标导航）",
                "required": ["button"],
                "forbidden": ["point", "drag", "timeout_s"],
            },
            {
                "name": "drag 通路（按下-移动-抬起，列表滚动）",
                "required": ["drag"],
                "forbidden": ["point", "button", "timeout_s", "duration"],
            },
        ],
    },
    "MaaRM_Probe": {
        "channel": "action",
        "impl_file": "maaracing_master/core/nav_graph.py",
        "impl_class": "ProbeAction",
        "title": "MaaRM_Probe 参数",
        "description": (
            "只读探针：跑一次 node 的识别并按 probe_id 记下结果，不改图状态。"
            "缺键不抛异常（只记 WARNING 并返回成功），所以两者由 schema 标必填"
        ),
        "keys": {
            "probe_id": {"kind": "str", "desc": "结果索引键", "min_length": 1, "required": True},
            "node": {"kind": "str", "desc": "要识别的真源节点名（带命名空间）", "min_length": 1, "required": True},
        },
    },
}


# --------------------------------------------------------------------------- 派生
def param_keys(bridge: str) -> set[str]:
    """某个桥允许的顶层参数键。"""
    return set(BRIDGES[bridge]["keys"])


def nested_param_keys() -> dict[tuple[str, str], set[str]]:
    """(桥, 子对象) → 允许的子键。子对象内部的未知键同样会静默失效。"""
    out: dict[tuple[str, str], set[str]] = {}
    for bridge, spec in BRIDGES.items():
        for key, key_spec in spec["keys"].items():
            props = key_spec.get("props")
            if props:
                out[(bridge, key)] = set(props)
    return out


def _by_channel(channel: str) -> dict[str, set[str]]:
    return {
        bridge: set(spec["keys"])
        for bridge, spec in BRIDGES.items()
        if spec["channel"] == channel
    }


def recognizer_param_keys() -> dict[str, set[str]]:
    """识别桥的顶层键白名单（truth.py 用同一口径）。"""
    return _by_channel("recognition")


def action_param_keys() -> dict[str, set[str]]:
    """动作桥的顶层键白名单（truth.py 用同一口径）。"""
    return _by_channel("action")


# --------------------------------------------------------------------------- 渲染
def _render_rect(channel: str, bounded: bool, desc: str | None) -> dict[str, Any]:
    """归一化矩形：识别文件复用公共 $defs，动作文件内联（动作文件刻意不引入 $defs）。"""
    if channel == "recognition":
        out: dict[str, Any] = {"$ref": "#/$defs/NormalizedRect"}
        return out
    out = {}
    if desc:
        out["description"] = desc
    out["type"] = "array"
    out["prefixItems"] = [{"type": "number"} for _ in range(4)]
    out["items"] = False
    if bounded:
        out["prefixItems"] = [
            {"type": "number", "minimum": 0, "maximum": 1} for _ in range(4)
        ]
    return out


def _render_point(spec: dict[str, Any]) -> dict[str, Any]:
    """二元点。给了 min/max 就按该值域（如色相 H 的 0–180）；否则默认归一化 0–1。"""
    if "min" in spec or "max" in spec:
        item: dict[str, Any] = {"type": "number"}
        if "min" in spec:
            item["minimum"] = spec["min"]
        if "max" in spec:
            item["maximum"] = spec["max"]
        return {"prefixItems": [item, item], "items": False}
    bounded = spec.get("bounded", True)
    item = (
        {"type": "number", "minimum": 0, "maximum": 1}
        if bounded
        else {"type": "number"}
    )
    return {"prefixItems": [item, item], "items": False}


def _render_key(
    spec: dict[str, Any], channel: str, enums: dict[str, list[str]] | None
) -> dict[str, Any]:
    """把一个键规格渲染成 JSON Schema 片段（顺序：title/description 先行，与现库风格一致）。

    `enums` 是「枚举真源」的装载值（键名 → 取值表），由调用方从实现代码里取来传入：
    本模块零依赖、不许 import `core/nav_graph.py`，所以枚举值不在这里手抄。
    """
    kind = spec["kind"]
    out: dict[str, Any] = {}

    if kind == "rect":
        return _render_rect(channel, spec.get("bounded", True), spec.get("desc"))

    if "title" in spec:
        out["title"] = spec["title"]
    if "desc" in spec:
        out["description"] = spec["desc"]

    if spec.get("enum_source"):
        source = spec["enum_source"]
        if not enums or source not in enums:
            raise ValueError(f"缺少枚举真源 {source!r} 的装载值（由调用方从实现代码取）")
        out["enum"] = list(enums[source])
        return out

    if kind == "point":
        out.update({"type": "array"}, **_render_point(spec))
        return out

    if kind == "str":
        out["type"] = "string"
        if "pattern" in spec:
            out["pattern"] = spec["pattern"]
        if "min_length" in spec:
            out["minLength"] = spec["min_length"]
        if "enum" in spec:
            out["enum"] = list(spec["enum"])
        return out

    if kind == "enum":
        out["enum"] = list(spec["enum"])
        return out

    if kind == "int":
        out["type"] = "integer"
        if "min" in spec:
            out["minimum"] = spec["min"]
        if "max" in spec:
            out["maximum"] = spec["max"]
        return out

    if kind == "num":
        out["type"] = "number"
        if "min" in spec:
            out["minimum"] = spec["min"]
        if "max" in spec:
            out["maximum"] = spec["max"]
        return out

    if kind == "bool":
        out["type"] = "boolean"
        return out

    if kind == "array":
        out["type"] = "array"
        items = spec.get("items")
        if items:
            out["items"] = _render_key(items, channel, enums)
        if "min_items" in spec:
            out["minItems"] = spec["min_items"]
        if "max_items" in spec:
            out["maxItems"] = spec["max_items"]
        return out

    if kind == "object":
        out["type"] = "object"
        props = {k: _render_key(v, channel, enums) for k, v in spec["props"].items()}
        out["properties"] = props
        required = [k for k, v in spec["props"].items() if v.get("required")]
        if required:
            out["required"] = required
        return out

    if kind == "value_map":
        out["type"] = "object"
        out["additionalProperties"] = _render_key(spec["values"], channel, enums)
        return out

    if kind == "any":
        return out

    raise ValueError(f"未知的键方言 kind={kind!r}")


def render_bridge_param(
    bridge: str, enums: dict[str, list[str]] | None = None
) -> dict[str, Any]:
    """渲染某个桥的 `*Param` 参数对象（段内 properties 由声明表键顺序决定）。

    `enums` 由调用方从实现代码装载（键名 → 取值表），本模块不手抄枚举值。
    """
    spec = BRIDGES[bridge]
    out: dict[str, Any] = {
        "title": spec["title"],
        "description": spec["description"],
        "type": "object",
    }
    out["properties"] = {
        key: _render_key(key_spec, spec["channel"], enums)
        for key, key_spec in spec["keys"].items()
    }
    required = [k for k, v in spec["keys"].items() if v.get("required")]
    if required:
        out["required"] = required
    variants = spec.get("variants")
    if variants:
        out["oneOf"] = [
            {
                "title": variant["name"],
                "required": list(variant["required"]),
                # JSON Schema 的 `false` 表示「该键一旦出现就不合法」——
                # 用它禁止另一支的选择键与专属旋钮，比 `not` 组合更短且一样硬。
                "properties": {key: False for key in variant.get("forbidden", ())},
            }
            for variant in variants
        ]
    return out


def normalized_rect_def() -> dict[str, Any]:
    """公共归一化矩形定义（原样搬进识别 schema 的 $defs）。"""
    return {
        "title": _NORMALIZED_RECT_DEF["title"],
        "description": _NORMALIZED_RECT_DEF["description"],
        "type": "array",
        "items": False,
        "prefixItems": [
            {"type": "number", "minimum": 0, "maximum": 1} for _ in range(4)
        ],
    }
