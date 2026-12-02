# -*- coding: utf-8 -*-
"""桥参数契约的三方对齐：声明表 ↔ 实现 ↔ 生成物（AST 扫描 + 结构比对）。

为什么要有这组用例
------------------
`custom_recognition_param` / `custom_action_param` 对 MaaFramework 是不透明 blob（官方
schema 定义为 `jsonDefaultObject`，框架原样透传、不解析内部键），所以「参数里能写哪些键」
这个契约只能由注册方自己维护。它一旦与实现漂移，表现是**校验全绿、真机静默失效**——
参数被原样吞掉，日志不报错，点击/识别在真机上什么都不发生。schema 此前只服务编辑器提示，
没有任何门禁消费它，这类漂移能长期存活（issue #99 的 7 条就是这么长出来的）。

三条对齐线
----------
G1 声明表 ↔ 实现：AST 扫桥类体里「实际读取的字面量键」（`.get/.pop/.setdefault` 首参与
   字符串下标），与声明表**双向**比对——多读（实现读了没声明）与多写（声明了没人读）都红。
   这是双向门禁：单看一边时 `mode` 这种「schema 与白名单一致地错」的键查不出来。
G2 声明表 ↔ 生成物：`tools/pipeline/schema/*.schema.json` 必须等于 `gen_schema` 的渲染
   结果（解析后结构比对，容忍格式化），并且渲染两次逐字节一致（防渲染器引入随机序）。
G3 检查器自身的有效性：用合成源码证明 G1 的差异函数两个方向都报，防止门禁「永远绿」。
   另附一条墓碑断言：mode / target / guarded_by 一旦被重新加回声明表就红。

G1 的扫描边界（别把它当全覆盖）
------------------------------
只认「桥类体里的字面量取键」：`.get/.pop/.setdefault` 的首参字面量，以及字符串下标
（`p["k"]`）。下面六类写法**扫不到**，且**当前没有例外表**兜底——出现即意味着契约漂移
可能悄悄逃过门禁：

1. 键名来自 helper 函数的返回值（`p.get(_key_of(x))`）；
2. 键名先存进变量再取（`k = "rect"; p.get(k)`）；
3. `**p` / `**param` 展开后按下标或关键字取；
4. `getattr(p, name)` 动态取属性；
5. 循环变量作键（`for k in keys: p[k]`）；
6. 其它动态构造（f-string 拼键、dict 查表后取等）。

要引入这几种写法，先扩扫描器，或把该键改回字面量取法——别指望门禁替你看见。

依据（写进代码而非只在提交里）：mode/target/guarded_by 的 0 读取结论来自 AST 扫描 +

依据（写进代码而非只在提交里）：mode/target/guarded_by 的 0 读取结论来自 AST 扫描 +
官方 schema 与 3.1 协议文档核对（mode 0 命中；target 仅动作节点级 7 处，参数内 target
非官方定义）。详见 `docs/adr/` 与 `tools/pipeline/schema/PROVENANCE.md`。
"""
from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
NAV_GRAPH = REPO / "maaracing_master" / "core" / "nav_graph.py"
CONTRACT_PATH = REPO / "maaracing_master" / "core" / "bridge_contract.py"
GEN_SCRIPT = REPO / "tools" / "pipeline" / "gen_schema.py"

# 读取键的三种常见写法（本仓库桥类里只用这几种取参数）。
_GET_ATTRS = ("get", "pop", "setdefault")


def _load(path: Path, name: str) -> Any:
    """按路径加载模块：测试不依赖包安装状态，也不想 import 整个 maaracing_master。"""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - 路径写错时才会到
        raise RuntimeError(f"无法加载 {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


contract = _load(CONTRACT_PATH, "maaracing_bridge_contract")
gen = _load(GEN_SCRIPT, "maaracing_gen_schema")


def _read_keys_from_source(source: str, class_name: str) -> set[str]:
    """扫一个类体，收集「字典取值用的字面量键」（.get("x") / p["x"] 这类）。"""
    targets = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ClassDef) and node.name == class_name
    ]
    if not targets:
        raise AssertionError(f"源码里找不到类 {class_name}")
    keys: set[str] = set()

    def literal(node: ast.AST) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return None

    for cls in targets:
        for node in ast.walk(cls):
            if isinstance(node, ast.Call):
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr in _GET_ATTRS
                    and node.args
                ):
                    key = literal(node.args[0])
                    if key is not None:
                        keys.add(key)
            elif isinstance(node, ast.Subscript):
                key = literal(node.slice)
                if key is not None:
                    keys.add(key)
    return keys


def _read_keys(bridge: str) -> set[str]:
    """某个桥实现类实际读取的参数键（从 impl_file / impl_class 两个声明字段定位）。"""
    spec = contract.BRIDGES[bridge]
    source = (REPO / spec["impl_file"]).read_text(encoding="utf-8")
    return _read_keys_from_source(source, spec["impl_class"])


def _declared(bridge: str) -> set[str]:
    """声明表认为该桥「可出现」的全部键：顶层键 + 子对象子键（子键同样被代码读取）。"""
    keys = contract.param_keys(bridge)
    for (owner, _, *_), nested in contract.nested_param_keys().items():
        if owner == bridge:
            keys |= nested
    return keys


def _diff(read: set[str], declared: set[str]) -> tuple[set[str], set[str]]:
    """双向差异：(实现读了但没声明, 声明了但没人读)。"""
    return read - declared, declared - read


def _module_constants(path: Path) -> dict[str, str]:
    """一个模块里「名字 = 字符串字面量」的顶层常量。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            out[node.targets[0].id] = node.value.value
    return out


def _module_path(module: str, level: int, base_dir: Path) -> Path | None:
    """把 import 的模块名换算成本仓库内的 .py 路径（只认包内自引用，认不出就跳过）。"""
    if level == 0:
        if not module.startswith("maaracing_master."):
            return None
        return REPO / (module.replace(".", "/") + ".py")
    anchor = base_dir
    for _ in range(level - 1):
        anchor = anchor.parent
    return anchor / (module.replace(".", "/") + ".py")


def _resolve_constants(path: Path, seen: set[Path] | None = None) -> dict[str, str]:
    """模块级字符串常量，含 `from ... import NAME as ALIAS` 这种别名。"""
    seen = set() if seen is None else seen
    if path in seen:
        return {}
    seen.add(path)
    out = _module_constants(path)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module:
            target = _module_path(node.module, node.level or 0, path.parent)
            if target is None or not target.is_file():
                continue
            imported = _resolve_constants(target, seen)
            for alias in node.names:
                value = imported.get(alias.name)
                if value is not None:
                    out[alias.asname or alias.name] = value
    return out


def _registered_bridges() -> dict[str, set[str]]:
    """从 nav_graph.py 的注册调用解析出「真实注册的桥名」，按渠道分组。

    注册首参是模块级常量名（个别是 `from .advance import ... as ...` 的别名），这里把
    「常量名 → 字符串字面量」解开，避免测试自己抄一遍桥名。
    """
    constants = _resolve_constants(NAV_GRAPH)
    tree = ast.parse(NAV_GRAPH.read_text(encoding="utf-8"))
    found: dict[str, set[str]] = {"recognition": set(), "action": set()}
    unresolved: list[str] = []
    for channel in found:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == f"register_custom_{channel}"
                and node.args
                and isinstance(node.args[0], ast.Name)
            ):
                raw = node.args[0].id
                name = constants.get(raw)
                if name is None:
                    unresolved.append(raw)
                    continue
                found[channel].add(name)
    assert not unresolved, (
        f"注册调用首参 {unresolved} 解不出字符串常量：请在实现文件里用模块级字面量命名桥"
    )
    return found


# --------------------------------------------------------------------- G1 实现对齐
@pytest.mark.parametrize("bridge", sorted(contract.BRIDGES))
def test_declared_equals_implemented(bridge: str) -> None:
    """声明表与实现类读取的键集合必须双向一致。"""
    read = _read_keys(bridge)
    declared = _declared(bridge)
    read_only, declared_only = _diff(read, declared)
    assert not read_only, (
        f"{bridge}：实现读了 {sorted(read_only)}，但声明表没声明——"
        f"真源节点写这些键会被 schema 提示为未知键，而实现其实在吃它们"
    )
    assert not declared_only, (
        f"{bridge}：声明表声明了 {sorted(declared_only)}，但实现从不读取——"
        f"这是幽灵键（真源写了也不生效），要么实现补读、要么从声明表删掉"
    )


def test_contract_covers_registered_bridges() -> None:
    """声明表与 nav_graph 的注册表必须是一组：新增桥不登记声明表即红。"""
    registered = _registered_bridges()
    for channel, names in registered.items():
        declared = {
            bridge
            for bridge, spec in contract.BRIDGES.items()
            if spec["channel"] == channel
        }
        assert names == declared, (
            f"{channel} 渠道：注册 {sorted(names)}，声明表 {sorted(declared)}；"
            f"少的一边要补上（新桥必须同时进声明表，否则 schema 与白名单都不认识它）"
        )


def test_ghost_keys_never_come_back() -> None:
    """墓碑断言：mode / target / guarded_by 已核定 0 读取，不许被重新加回声明表。"""
    all_keys = {bridge: _declared(bridge) for bridge in contract.BRIDGES}
    for ghost in ("mode", "guarded_by", "target"):
        holders = sorted(bridge for bridge, keys in all_keys.items() if ghost in keys)
        assert not holders, (
            f"{ghost} 被重新声明进 {holders}：这三个键已核定 0 读取（AST 扫描 + 官方 schema），"
            f"加回会让真源重新写出静默失效的键"
        )


# ------------------------------------------------------------- G2 生成物对齐
@pytest.mark.parametrize("path", sorted(gen.render(contract)))
def test_generated_schema_matches_contract(path: Path) -> None:
    """仓里入库的 schema 必须等于渲染结果（解析后结构比对，容忍格式化差异）。"""
    expected = gen.render(contract)[path]
    actual = json.loads(path.read_text(encoding="utf-8"))
    diff = gen._first_diff(expected, actual)
    assert not diff, f"{path.name} 与声明表不一致，首个差异 {diff}；跑 gen_schema.py 重生成"


def test_generated_schema_documents_itself() -> None:
    """文件头必须写明「谁生成、勿手改、怎么重跑」——否则半年后一定有人手改生成物。"""
    for path in gen.render(contract):
        doc = json.loads(path.read_text(encoding="utf-8"))
        comment = doc.get("$comment", "")
        assert "gen_schema.py" in comment and "勿手改" in comment, f"{path.name} 缺生成物头注"


def test_every_declared_bridge_has_dispatch_envelope() -> None:
    """每个声明过的桥都要有 if/then 段：桥名 const 匹配是唯一的分发机制（无 oneOf）。"""
    for path, doc in gen.render(contract).items():
        channel = path.name.split(".")[1]  # custom.recognition.schema.json → recognition
        consts = [
            envelope["if"]["properties"][f"custom_{channel}"]["const"]
            for envelope in doc["allOf"]
        ]
        declared = [
            bridge
            for bridge, spec in contract.BRIDGES.items()
            if spec["channel"] == channel
        ]
        assert consts == declared, f"{path.name} 的 if/then 段与声明表桥序不一致"


def test_render_is_deterministic() -> None:
    """渲染两次必须逐字节一致：生成物 diff 里不该出现与内容无关的抖动。"""
    first = {path: gen.dumps(doc) for path, doc in gen.render(contract).items()}
    second = {path: gen.dumps(doc) for path, doc in gen.render(contract).items()}
    assert first == second, "同一份声明表渲染出两份不同文本，渲染器引入了不确定性"


# ------------------------------------------------------- G3 检查器自身的有效性
def test_diff_reports_both_directions() -> None:
    """合成用例：G1 的差异函数必须两边都报，否则门禁会「永远绿」。"""
    read = {"implemented", "extra_read"}
    declared = {"implemented", "extra_declared"}
    read_only, declared_only = _diff(read, declared)
    assert read_only == {"extra_read"}
    assert declared_only == {"extra_declared"}


def test_reader_scans_get_and_subscript() -> None:
    """合成用例：扫描器要覆盖 `.get(...)` 与 `p[...]` 两种写法，且不把无关字面量算进来。"""
    source = (
        "class Sample:\n"
        "    def apply(self, param):\n"
        "        first = param.get('by_get')\n"
        "        second = param['by_subscript']\n"
        "        third = param.get(dynamic_name)\n"
        "        return first, second, third\n"
    )
    assert _read_keys_from_source(source, "Sample") == {"by_get", "by_subscript"}


# ------------------------------------------------ G4 语义约束（二选一 / 枚举 / 值域）
def _action_param(bridge: str) -> dict[str, Any]:
    doc = gen.render(contract)[gen.ACTION_FILE]
    for envelope in doc["allOf"]:
        if envelope["if"]["properties"]["custom_action"]["const"] == bridge:
            return envelope["then"]["properties"]["custom_action_param"]
    raise AssertionError(f"动作 schema 里没有 {bridge} 的段")


def _recognition_param(bridge: str) -> dict[str, Any]:
    return gen.render(contract)[gen.RECOGNITION_FILE]["$defs"][f"{bridge}Param"]


def test_input_forces_exactly_one_of_point_and_button() -> None:
    """point / button 必须且只能给一个：schema 用 oneOf 两分支，各自禁掉另一支的键与旋钮。

    实现（`InputAction.run`）是 `(point is None) == (button is None) → ERROR`，
    不给、都给都算配置错误；schema 这边提前拦住，别等真机日志里才看见。
    """
    param = _action_param("MaaRM_Input")
    branches = param["oneOf"]
    assert [b["required"] for b in branches] == [["point"], ["button"]]
    assert [set(b["properties"]) for b in branches] == [
        {"button", "duration"},
        {"point", "timeout_s"},
    ], "point 分支只认 timeout_s、button 分支只认 duration；跨支旋钮应被禁止"


def test_button_enum_comes_from_implementation() -> None:
    """button 的枚举必须等于实现里的 GAMEPAD_BUTTONS 键表——不手抄、不漂移。"""
    param = _action_param("MaaRM_Input")
    assert param["properties"]["button"]["enum"] == gen.load_enum_tables()["GAMEPAD_BUTTONS"]
    assert "LT" not in param["properties"]["button"]["enum"], "扳机是模拟量，不进按键表"


def test_numeric_domains_are_semantic() -> None:
    """值域按语义给：色相是 OpenCV H∈[0,180]，归一化矩形是 [0,1]（settle 也不例外）。"""
    hue = _recognition_param("MaaRM_Template")["properties"]["color_assert"]["properties"]["hue"]
    assert hue["prefixItems"][0]["minimum"] == 0
    assert hue["prefixItems"][0]["maximum"] == 180, "色相不是归一化坐标，不能套 0–1"
    settle_rect = _action_param("MaaRM_Click")["properties"]["settle"]["properties"]["rect"]
    assert settle_rect["prefixItems"][0]["maximum"] == 1, "settle.rect 与节点 rect 同口径"
