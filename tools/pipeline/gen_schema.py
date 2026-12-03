#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从单一声明表渲染两份编辑器用 JSON Schema（生成器；纯标准库）。

生成物：
- tools/pipeline/schema/custom.recognition.schema.json
- tools/pipeline/schema/custom.action.schema.json

真源只有一个：maaracing_master/core/bridge_contract.py。本脚本只负责「把声明表翻译成
JSON Schema」，不承载任何参数语义；桥的参数键、类型、必填、文案都在声明表里。

为什么还要生成这两份文件（而不是运行时读声明表）：编辑器（MPE / IDEA / VSCode 的 JSON
Schema 支持）只认 `.schema.json` 文件；`pipeline.schema.json` 通过同目录相对 `$ref`
（`./custom.recognition.schema.json`、`./custom.action.schema.json`）把它们挂进官方快照，
所以文件名与相对路径是**契约的一部分，不能改**。

用法：
- 重新生成：`.venv\\Scripts\\python.exe tools/pipeline/gen_schema.py`
- 只校验：上面的命令加 `--check`（内容不一致时以非零码退出，CI/本地都用这个）

比对口径：解析后结构比对（容忍格式化差异），再附加「渲染两次字节相同」的确定性检查。
不做「入库文件 vs 渲染结果」的逐字节比对——IDE 手滑格式化就会假红，而仓库没有
`.editorconfig` 去约束它。
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
SCHEMA_DIR = Path(__file__).resolve().parent / "schema"
CONTRACT_PATH = REPO / "maaracing_master" / "core" / "bridge_contract.py"
NAV_GRAPH_PATH = REPO / "maaracing_master" / "core" / "nav_graph.py"

RECOGNITION_FILE = SCHEMA_DIR / "custom.recognition.schema.json"
ACTION_FILE = SCHEMA_DIR / "custom.action.schema.json"

GENERATED_COMMENT = (
    "由 tools/pipeline/gen_schema.py 从 maaracing_master/core/bridge_contract.py 生成；"
    "请勿手改——改键请改声明表后重跑该脚本（--check 只校验不写盘）。"
)

RECOGNITION_TITLE = "MaaRM Custom Recognition Schema"
RECOGNITION_DESC = (
    "MaaRacingMaster 自定义识别参数契约（官方 pipeline.schema.json 的 custom 扩展槽，同目录引用）。"
    "本文件是生成物，勿手改。"
)
ACTION_TITLE = "MaaRM Custom Action Schema"
ACTION_DESC = (
    "MaaRacingMaster 自定义动作参数契约（官方 pipeline.schema.json 的 custom 扩展槽，同目录引用）。"
    "本文件是生成物，勿手改。"
)


def load_contract() -> Any:
    """按文件路径加载声明表，避免 import 整个 maaracing_master 包（保持零依赖可跑）。"""
    spec = importlib.util.spec_from_file_location("maaracing_bridge_contract", CONTRACT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载声明表：{CONTRACT_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_enum_tables() -> dict[str, list[str]]:
    """从实现代码里取「枚举真源」（当前只有 `GAMEPAD_BUTTONS`），不在这里手抄一份。

    声明表零依赖、不许 import core/nav_graph.py（那会把 maa 拖进纯标准库环境），
    所以枚举值由本生成器用 AST 从实现里读出，再喂给 `render_bridge_param`。
    读不到就 fail loud——静默回退成「无枚举」等于把契约悄悄放宽。
    """
    tree = ast.parse(NAV_GRAPH_PATH.read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "GAMEPAD_BUTTONS"
            and isinstance(node.value, ast.Dict)
        ):
            keys = [
                k.value
                for k in node.value.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            ]
            if not keys:
                raise RuntimeError("GAMEPAD_BUTTONS 里取不到字符串键")
            return {"GAMEPAD_BUTTONS": keys}
    raise RuntimeError(f"在 {NAV_GRAPH_PATH.name} 里找不到 GAMEPAD_BUTTONS 字典")


def _envelope(bridge: str, channel: str, param_schema: dict[str, Any]) -> dict[str, Any]:
    """一段 if/then：桥名命中时把参数对象绑定到该段。

    这段是「壳」，不是数据——官方 CustomRecognitionV2 / CustomActionV2 把节点 `param`
    对象挂到 `$defs/CustomRecognition`，所以我们这两份片段必须作用在 param 对象这一层。
    """
    return {
        "if": {
            "properties": {f"custom_{channel}": {"const": bridge}},
            "required": [f"custom_{channel}"],
        },
        "then": {
            "properties": {f"custom_{channel}_param": param_schema},
        },
    }


def render_recognition(mod: Any, enums: dict[str, list[str]]) -> dict[str, Any]:
    bridges = [b for b, s in mod.BRIDGES.items() if s["channel"] == "recognition"]
    doc: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$comment": GENERATED_COMMENT,
        "title": RECOGNITION_TITLE,
        "description": RECOGNITION_DESC,
        "type": "object",
        "allOf": [
            _envelope(
                bridge,
                "recognition",
                {"$ref": f"#/$defs/{bridge}Param"},
            )
            for bridge in bridges
        ],
        "$defs": {"NormalizedRect": mod.normalized_rect_def()},
    }
    for bridge in bridges:
        doc["$defs"][f"{bridge}Param"] = mod.render_bridge_param(bridge, enums)
    return doc


def render_action(mod: Any, enums: dict[str, list[str]]) -> dict[str, Any]:
    bridges = [b for b, s in mod.BRIDGES.items() if s["channel"] == "action"]
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$comment": GENERATED_COMMENT,
        "title": ACTION_TITLE,
        "description": ACTION_DESC,
        "type": "object",
        "allOf": [
            _envelope(bridge, "action", mod.render_bridge_param(bridge, enums))
            for bridge in bridges
        ],
    }


def render(mod: Any) -> dict[Path, dict[str, Any]]:
    enums = load_enum_tables()
    return {
        RECOGNITION_FILE: render_recognition(mod, enums),
        ACTION_FILE: render_action(mod, enums),
    }


_INLINE_LIMIT = 96
_INDENT = "    "


def _inline(obj: Any) -> str:
    """把一段结构压成单行（沿用仓库现有 schema 的写法：对象带内侧空格、数组不带）。"""
    if isinstance(obj, dict):
        if not obj:
            return "{}"
        body = ", ".join(
            f"{json.dumps(k, ensure_ascii=False)}: {_inline(v)}" for k, v in obj.items()
        )
        return "{ " + body + " }"
    if isinstance(obj, list):
        if not obj:
            return "[]"
        return "[" + ", ".join(_inline(v) for v in obj) + "]"
    return json.dumps(obj, ensure_ascii=False)


def _emit(obj: Any, level: int) -> str:
    """短的压成单行、长的按 4 空格缩进展开——比纯 json.dumps 更接近现有文件的排版。"""
    text = _inline(obj)
    if not isinstance(obj, (dict, list)) or len(text) <= _INLINE_LIMIT:
        return text
    pad = _INDENT * level
    inner_pad = _INDENT * (level + 1)
    if isinstance(obj, dict):
        entries = list(obj.items())
        lines = ["{"]
        for index, (key, value) in enumerate(entries):
            comma = "," if index < len(entries) - 1 else ""
            rendered = _emit(value, level + 1)
            lines.append(f'{inner_pad}{json.dumps(key, ensure_ascii=False)}: {rendered}{comma}')
        lines.append(pad + "}")
        return "\n".join(lines)
    lines = ["["]
    for index, value in enumerate(obj):
        comma = "," if index < len(obj) - 1 else ""
        lines.append(f"{inner_pad}{_emit(value, level + 1)}{comma}")
    lines.append(pad + "]")
    return "\n".join(lines)


def dumps(doc: dict[str, Any]) -> str:
    """固定渲染口径：4 空格缩进、不转义中文、末尾单个换行、键序按声明表顺序。"""
    text = _emit(doc, 0) + "\n"
    # 排版自检：渲染出来的文本必须能原样解析回同一个结构（排版器不许造非法 JSON）。
    if json.loads(text) != doc:
        raise RuntimeError("渲染排版损坏了 JSON 结构")
    return text


def _first_diff(expected: Any, actual: Any, path: str = "") -> str:
    """给 `--check` 用的首个差异路径（结构比对，忽略格式化）。"""
    if type(expected) is not type(actual):
        return f"{path or '<root>'}：类型不同（期望 {type(expected).__name__}，实际 {type(actual).__name__}）"
    if isinstance(expected, dict):
        for key in expected:
            if key not in actual:
                return f"{path}/{key}：生成物缺少该键"
        for key in actual:
            if key not in expected:
                return f"{path}/{key}：生成物多出该键"
        for key in expected:
            diff = _first_diff(expected[key], actual[key], f"{path}/{key}")
            if diff:
                return diff
        return ""
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return f"{path}：数组长度不同（期望 {len(expected)}，实际 {len(actual)}）"
        for index, (exp, act) in enumerate(zip(expected, actual, strict=True)):
            diff = _first_diff(exp, act, f"{path}[{index}]")
            if diff:
                return diff
        return ""
    if expected != actual:
        return f"{path}：期望 {expected!r}，实际 {actual!r}"
    return ""


def main(argv: list[str]) -> int:
    check_only = "--check" in argv
    mod = load_contract()
    rendered = render(mod)

    # 确定性自检：同一份声明表渲染两次必须逐字节一致（防渲染器引入随机顺序）。
    for path, doc in rendered.items():
        if dumps(doc) != dumps(render(mod)[path]):
            print(f"[gen_schema] 渲染不可重复：{path.name}", file=sys.stderr)
            return 2

    problems: list[str] = []
    written: list[str] = []
    for path, doc in rendered.items():
        text = dumps(doc)
        if check_only:
            if not path.exists():
                problems.append(f"{path.name}：生成物不存在")
                continue
            actual = json.loads(path.read_text(encoding="utf-8"))
            diff = _first_diff(doc, actual)
            if diff:
                problems.append(f"{path.name}：与声明表不一致，首个差异 {diff}")
            continue
        path.write_text(text, encoding="utf-8", newline="\n")
        written.append(path.name)

    if check_only:
        if problems:
            print("[gen_schema] 生成物与声明表不一致：", file=sys.stderr)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            print(
                "  修：跑 `.venv\\Scripts\\python.exe tools/pipeline/gen_schema.py` 重生成；"
                "不要直接改生成物。",
                file=sys.stderr,
            )
            return 1
        print("[gen_schema] OK：两份 schema 与声明表一致")
        return 0

    for name in written:
        print(f"[gen_schema] 已生成 {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
