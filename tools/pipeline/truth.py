#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""节点真源自洽校验（CI 闸门；纯标准库）。

主入口校验四组硬约束：
1. 图自洽：next/on_error 引用闭合、**And/Or 按名子项引用闭合**、入口可达、无出口告警、
   跨锚点重复识别告警；纯锚点（attach._anchor_only）豁免不可达/无出口，但必须被引用
   或声明 attach._module_driven；
2. 输入通道：真源不得用框架内置输入 action（Click/Swipe/Key…）——控制器输入接口是
   成功占位，内置 action 会假成功而屏幕上什么都不发生；
3. 几何合法：一切 rect/roi/box 为 4 元数值、值域 [0,1] 且 x1<x2、y1<y2；
4. 分层红线：core 真源不得占用或引用模块命名空间的节点名——节点名全城唯一、无命名
   空间，core/plugin 的分离只能靠引用方向单向守住。"引用"包括 next/on_error、
   And/Or 子项与 anchor 对象 value。

归档鉴宝时期的 policy 交叉校验助手（cross_checks / anchor_face_checks /
stage_face_checks / page_checks）保留给离线工具做历史数据核对，主入口不再扫描策略表。

用法：python tools/pipeline/truth.py    （纯标准库，CI 零依赖直接运行）
"""
from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
PACK = REPO / "maaracing_master"
# 真源按目录发现（不再硬编码文件名/模块名）：core 目录缺席是合法状态（尚无跨模块
# 共用链）；插件侧同理——每个带 module.py 的插件目录自动进校验范围，插件增删、
# 单插件退役都不需要回头改本文件。分层面（policy 表）是模块可选物：只对本域有
# policy 表的插件做两面交叉校验（如 speedrush 的线性玩法无 policy，只进图侧校验）。
CORE_PIPELINE_DIR = PACK / "core" / "resources" / "pipeline"
# MaaFW 共享默认值文件（顶层 "Default" 键装节点级字段默认值）。键是字段名不是节点名，
# 不是节点图——校验器跳过；套用由 core/nav_graph 的加载边界负责（maafw 5.12.3 无
# 原生 DefaultPipelineMgr，实证 2026-11-21）。
DEFAULT_PIPELINE_FILENAME = "default_pipeline.json"
# 启动步骤自有的导航链（ADR-0018）：不并入所有模块的图，由启动步骤显式加载。
# 但它仍然是 core 侧真源，分层红线与引用闭合一样要机检。
STARTUP_DIR = PACK / "core" / "resources" / "startup"
PLUGINS_DIR = PACK / "plugins"


# 与 core/paths.py 的模块数据目录同口径：身份必须是单段安全名称。
_SAFE_ID = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]*$")


def _module_dirs() -> list[Path]:
    """plugins/ 下含 manifest.py 的插件目录（身份与校验范围的判据来源）。

    入口文件名由 manifest.MODULE_CLASS 声明，可以不是 module.py；目录只负责
    定位文件，身份取 manifest.ID。
    """
    if not PLUGINS_DIR.is_dir():
        return []
    return sorted(p for p in PLUGINS_DIR.iterdir()
                  if p.is_dir() and (p / "manifest.py").is_file())


def _read_manifest_id(manifest: Path) -> str | None:
    """读 manifest.py 顶层**唯一** ``ID = "..."`` 字面量。

    多次赋值时 Python 取最后一次、静态扫描取第一次就会与运行期分叉；因此只要
    出现重号或非字面量赋值，就返回 None 交门禁报出，不挑其中一个当真源。
    注解赋值不在当前契约内，同样判为不可用。
    """
    try:
        tree = ast.parse(manifest.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return None
    found: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) \
                and isinstance(node.target, ast.Name) and node.target.id == "ID":
            return None
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "ID" for t in node.targets):
            continue
        if (len(node.targets) != 1
                or not isinstance(node.value, ast.Constant)
                or not isinstance(node.value.value, str)):
            return None
        found.append(node.value.value)
    return found[0] if len(found) == 1 else None


PLUGIN_IDS: dict[Path, str] = {}
for _plugin_dir in _module_dirs():
    _pid = _read_manifest_id(_plugin_dir / "manifest.py")
    if _pid is not None:
        PLUGIN_IDS[_plugin_dir] = _pid

MODULE_NS = frozenset(PLUGIN_IDS.values())
# 退役插件命名空间冻结名单：归档区不参与默认扫描，但其命名空间仍属「业务层」——
# core 真源占用或点名这些前缀同样是分层红线违规。随插件退役/复活维护。
RETIRED_MODULE_NS = frozenset({"treasure", "speedrush"})
KNOWN_MODULE_NS = MODULE_NS | RETIRED_MODULE_NS
PLUGIN_PIPELINE_DIRS = [d / "resources" / "pipeline" for d in _module_dirs()
                        if (d / "resources" / "pipeline").is_dir()]


def _public_node_prefixes() -> frozenset[str]:
    """core 真源现有的节点前缀（插件 ID 不得占用，否则节点命名空间重叠）。"""
    prefixes: set[str] = set()
    for d in (CORE_PIPELINE_DIR, STARTUP_DIR):
        if not d.is_dir():
            continue
        for f in d.rglob("*.json"):
            if f.name == DEFAULT_PIPELINE_FILENAME:
                continue
            try:
                nodes = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(nodes, dict):
                continue
            for name in nodes:
                if isinstance(name, str) and not name.startswith("$") and "." in name:
                    prefixes.add(name.split(".", 1)[0])
    return frozenset(prefixes)


def _display(path: Path) -> str:
    """诊断展示用路径：仓库内用相对路径，仓库外（测试临时目录）用绝对路径。"""
    try:
        return str(path.relative_to(REPO))
    except ValueError:
        return str(path)


def manifest_id_checks() -> list[str]:
    """插件身份校验：ID 必须存在、唯一、是合法单段名，且不占用公共节点前缀。"""
    problems: list[str] = []
    public = _public_node_prefixes()
    seen: dict[str, Path] = {}
    for d in _module_dirs():
        manifest = d / "manifest.py"
        rel = _display(manifest)
        raw = _read_manifest_id(manifest)
        if raw is None:
            problems.append(f"{rel}: 缺唯一顶层字符串字面量 ID（重号/非字面量不可用作身份）")
            continue
        if not _SAFE_ID.fullmatch(raw):
            problems.append(f"{rel}: ID {raw!r} 不是合法单段名称"
                            "（字母/数字/下划线开头，只含字母数字下划线连字符）")
            continue
        if raw in public:
            problems.append(f"{rel}: ID {raw!r} 与公共节点前缀冲突")
            continue
        if raw in seen:
            problems.append(f"{rel}: ID {raw!r} 与 {_display(seen[raw])} 重复")
            continue
        seen[raw] = manifest
    return problems


def plugin_prefix_checks(graph: dict, origin: dict) -> list[str]:
    """插件图节点必须以自己的 manifest.ID 作前缀；目录名或他人 ID 都不行。"""
    problems: list[str] = []
    owners = {d.resolve(): mid for d, mid in PLUGIN_IDS.items()}
    for name, f in origin.items():
        resolved = f.resolve()
        owner = next((d for d in owners if d in resolved.parents), None)
        if owner is None:
            continue
        want = owners[owner]
        prefix, _, node_part = name.partition(".")
        if prefix != want or not node_part:
            problems.append(
                f"{name}（{_display(f)}）: 节点名必须写成 <manifest.ID>.<节点>，"
                f"前缀取 {want!r}（目录名与他人 ID 都不行）")
    return problems


def module_policy_path(module: str, plugins_dir: Path = PLUGINS_DIR) -> Path:
    """模块 policy 表路径约定：<plugins>/<module>/resources/policy/<module>.policy.json。"""
    return plugins_dir / module / "resources" / "policy" / f"{module}.policy.json"


def scope_by_plugin(graph: dict, origin: dict, plugin_dir: Path) -> dict:
    """按 origin 圈出属于某插件目录的节点子图。

    多模块合并图中各模块的面互不相干：模板集比对、页面等集、spec 引用都只能在
    本模块的子图上做（policy_checks 与测试同用这一份圈定口径）。"""
    return {n: graph[n] for n, f in origin.items() if plugin_dir in f.parents}


def att(n: dict) -> dict:
    """节点元数据统一从 attach 读（3.1 唯一文档化扩展位；顶层 `_xxx` 会被框架丢弃）。"""
    return n.get("attach") or {}


def pipeline_files(extra_dirs: tuple[Path, ...] = ()) -> list[Path]:
    files: list[Path] = []
    for d in [CORE_PIPELINE_DIR, STARTUP_DIR, *PLUGIN_PIPELINE_DIRS, *extra_dirs]:
        if d.is_dir():
            files += sorted(p for p in d.rglob("*.json")
                            if not p.name.startswith(".")
                            and p.name != DEFAULT_PIPELINE_FILENAME)
    return files


def load_graph(extra_dirs: tuple[Path, ...] = ()) -> tuple[dict, dict]:
    """合并全部 pipeline 真源 → (节点表, 节点→来源文件)。

    同名节点出现在两个文件 = 双真源，直接失败（协议层节点名全城唯一，静默覆盖
    会让其中一份成为死文件）。

    `$` 前缀根级键一律跳过——协议明文「以 $ 开头的 JSON root field 不会被解析」，
    MaaFW 不认它们；MPE 保存时会回写 `$__mpe_config_*`（画布配置）与
    `$__mpe_external_*`（跨文件外部节点占位），校验器必须与框架同口径，否则把
    工具元数据当节点，凭空冒出「入口不可达/无出口」告警与节点数漂移。
    """
    graph: dict = {}
    origin: dict = {}
    for f in pipeline_files(extra_dirs):
        for name, node in _load(f).items():
            if name.startswith("$"):
                continue
            if name in origin:
                raise ValueError(f"节点名重复（双真源）: {name} 同见于 {origin[name]} 与 {f}")
            graph[name] = node
            origin[name] = f
    return graph, origin


def namespace_checks(graph: dict, origin: dict) -> list[str]:
    """分层红线：通用层（core）不得点名业务层（plugins/<id>）。

    两条：① core 真源里的节点不得占用模块命名空间；② core 节点**任何按名字指人的
    位置**（next/on_error、And/Or 子项、anchor 对象 value）都不得引用模块命名空间的
    节点。方向唯一合法解 = 业务层引用通用层锚点。
    合并单次 post 是协议约束（节点名全城唯一），所以"分离"只能靠引用方向守住。
    ② 的口径 2026-09-11 从"只看 next/on_error"扩到 all_name_refs：And/Or 按名引用
    是真引用（运行期取被引用节点的识别定义），只堵 next 等于给红线留一条后门。
    """
    problems: list[str] = []
    for name, f in origin.items():
        if CORE_PIPELINE_DIR not in f.parents and STARTUP_DIR not in f.parents:
            continue
        ns = name.split(".", 1)[0]
        if ns in KNOWN_MODULE_NS:
            problems.append(f"core 真源占用模块命名空间: {name}（{f.name}）→ 不得占用 {ns}")
        for ref in all_name_refs(graph[name]):
            if ref.split(".", 1)[0] in KNOWN_MODULE_NS:
                problems.append(
                    f"core 真源引用模块节点: {name} → {ref}（{f.name}）"
                    f"→ 通用层不得点名业务层，改由模块侧声明该边")
    return problems


def ref_name(r: Any) -> str | None:
    """next/on_error 元素 → 节点名；兼容字符串与对象形式 NodeAttr。"""
    if isinstance(r, str):
        return r
    if isinstance(r, dict) and isinstance(r.get("name"), str):
        return r["name"]
    return None


def and_or_refs(node: dict) -> list[str]:
    """节点识别树里所有 And/Or（any_of/all_of）的**按名引用子项**，v1/v2 两种形态都走。

    为什么必须自己闭合（5.12.3 实测，commit `47c3751`）：
      · `any_of: ["不存在的节点"]` → post_pipeline **不报错**，运行期才
        `PipelineTask collect_ocr_from_sub_recognitions: Bad sub ref` +
        `Recognizer::or_ failed to get pipeline data for node` → 整个 Or 判未命中，
        该节点永不进入、任务静默失败。而 next/on_error 里的同类拼错是加载期就拦。
      · 子项里的 `[Anchor]名` **同样按字面节点名解析**（实测 Bad sub ref 原文带
        `[Anchor]` 前缀），锚点晚绑定在这条路上不可用——出现即判死引用。
    框架给的"引用而不复制识别规格"是省真源行数的正路，但它不带闭合校验，
    所以这道闸是把"复制但一定对"换成"引用且仍然可证"的前提。
    """
    out: list[str] = []

    def take(container: Any) -> None:
        if not isinstance(container, dict):
            return
        for key in ("any_of", "all_of"):
            lst = container.get(key)
            if not isinstance(lst, list):
                continue
            for sub in lst:
                if isinstance(sub, str):
                    out.append(sub)
                elif isinstance(sub, dict):
                    walk(sub)

    def walk(obj: Any) -> None:
        if not isinstance(obj, dict):
            return
        take(obj)                       # v1：any_of/all_of 平铺在本层
        reco = obj.get("recognition")
        if isinstance(reco, dict):
            take(reco)                  # v2：参数与类型同级
            take(reco.get("param"))     # v2：参数在 param 里
        elif isinstance(reco, list):
            for r in reco:
                walk(r)

    walk(node)
    return out


def all_name_refs(node: dict) -> list[str]:
    """节点里一切"按名字指人"的位置——分层红线的完整口径。

    不含 `roi`/`target` 的字符串形式：那两类指的是"该节点上次跑出来的框"（运行期
    状态，且合法支持 `[Anchor]`），不是静态可闭合的图边。
    """
    refs: list[str] = []
    for key in ("next", "on_error"):
        for r in node.get(key) or []:
            name = ref_name(r)
            if name:
                refs.append(name)
    refs.extend(and_or_refs(node))
    anch = node.get("anchor")
    if isinstance(anch, dict):
        refs.extend(v for v in anch.values() if isinstance(v, str) and v)
    return refs


def custom_recognitions(node: dict) -> list[tuple[str | None, dict]]:
    """取节点声明的 (Custom 识别名, 参数表) 列表，**两种协议形态 + 整棵组合树全兼容**。

    v1 平铺：节点顶层 `custom_recognition` + `custom_recognition_param`；
    v2 归一：`recognition: {type, param:{custom_recognition, custom_recognition_param}}`
    ——MPE 保存时统一按 v2 写回（框架两种都吃）。只认其中一种形态的读取方会在
    MPE 存盘后静默拿到空值（重复识别机检、模板契约断言都会假装通过）。
    `Or.any_of` / `And.all_of` 的内联子项逐个展开，且递归到任意深度——只走 any_of
    会让 `And` 里包着的识别件整套逃过参数键检查。
    """
    out: list[tuple[str | None, dict]] = []

    def level(n: dict) -> bool:
        p = n.get("custom_recognition_param")
        if isinstance(p, dict):
            out.append((n.get("custom_recognition"), p))
            return True
        return False

    def walk(n: Any) -> None:
        if not isinstance(n, dict) or level(n):
            return
        reco = n.get("recognition")
        if isinstance(reco, list):
            for sub in reco:
                walk(sub)
            return
        if isinstance(reco, dict) and level(reco.get("param") or {}):
            return
        for holder in (n, reco, (reco or {}).get("param") if isinstance(reco, dict) else None):
            if not isinstance(holder, dict):
                continue
            for key in ("any_of", "all_of"):
                lst = holder.get(key)
                if isinstance(lst, list):
                    for sub in lst:
                        walk(sub)

    walk(node)
    return out


def custom_reco_params(node: dict) -> list[dict]:
    """只要参数表的简写（口径与 custom_recognitions 一致）。"""
    return [p for _name, p in custom_recognitions(node)]


# 框架内置的**输入类** action：一律不得出现在真源里。
# 依据（一手）：① .venv/Lib/site-packages/maa/define.py 的 ActionEnum（MaaFW 5.12.3
# 实际绑定的动作全集）；② core/nav_graph.py WgcapController——v4 的 Tasker 绑的是它
# （宪法 6：帧只从中心缓存来），而它的 click/swipe/touch_*/click_key/input_text/
# key_down/key_up/start_app/stop_app **全部是 `return True` 占位**，真实输入一律走
# MaaRM_Click / MaaRM_Input → Clicker（platform 层）。
# 后果：写了内置输入 action 的节点会**假成功**——框架报执行成功、日志干净、屏幕上
# 一个输入都没发生。这是最难查的一类故障，所以在这里硬拦。
BANNED_BUILTIN_ACTIONS = frozenset({
    "Click", "LongPress", "Swipe", "MultiSwipe", "ClickKey", "LongPressKey",
    "InputText", "Scroll", "TouchDown", "TouchMove", "TouchUp",
    "KeyDown", "KeyUp", "StartApp", "StopApp",
})


def action_type(node: dict) -> str | None:
    """节点 action 的类型名；兼容 v1 字符串（`"action": "Click"`）与
    v2 对象（`"action": {"type": "Custom", "param": {...}}`）两种形态。"""
    a = node.get("action")
    if isinstance(a, str):
        return a
    if isinstance(a, dict):
        t = a.get("type")
        return t if isinstance(t, str) else None
    return None


def custom_action(node: dict) -> tuple[str | None, dict]:
    """取 Custom 动作的 (动作名, 参数表)，v1 字符串与 v2 对象两种形态都认。

    v1：`action: "Custom"` + **节点顶层** `custom_action` / `custom_action_param`；
    v2：`action: {type: "Custom", param: {custom_action, custom_action_param}}`。
    只按 v2 读会在 v1 节点上拿到空参数（或直接对字符串取 `.get` 抛异常）。
    """
    a = node.get("action")
    if isinstance(a, str):
        if a != "Custom":
            return None, {}
        src: Any = node
    elif isinstance(a, dict):
        if a.get("type") != "Custom":
            return None, {}
        src = a.get("param")
    else:
        return None, {}
    if not isinstance(src, dict):
        return None, {}
    name = src.get("custom_action")
    param = src.get("custom_action_param")
    return (name if isinstance(name, str) and name else None), \
        (param if isinstance(param, dict) else {})


def action_checks(full: dict) -> list[str]:
    """校验器第 8 条：真源里的 action 只能是 Custom（或无副作用的内置类型）。"""
    problems: list[str] = []
    for name, n in full.items():
        t = action_type(n)
        if t in BANNED_BUILTIN_ACTIONS:
            problems.append(
                f"{name}: action={t} 是框架内置输入动作，但 v4 的控制器输入接口全部"
                f"占位返回成功（WgcapController）——节点会假成功而屏幕上什么都不发生"
                f"→ 改用 MaaRM_Click（点识别框中心）或 MaaRM_Input（固定坐标/手柄按键）")
    return problems


# ---------------------------------------------------------------------------
# 第 11 条：桥参数键白名单（2026-11-30）
#
# 为什么需要：`custom_recognition_param` / `custom_action_param` 对框架是不透明 blob
# （官方定义为 jsonDefaultObject，框架不解析内部键，契约由注册方自负），键名拼错、
# 用了旧键、把 `rect` 写成 `roi`，都会得到「校验全绿、真机静默失效」——本仓库最贵的
# 一类故障。这里按**代码实际读取的键**拦真源多写的键；漏写必需的键不在本条范围
# （那是各识别器的运行期判据）。
#
# 白名单不再手写，真源是 maaracing_master/core/bridge_contract.py（桥参数契约表）：
# 同一份声明表既派生这里的白名单，又渲染 tools/pipeline/schema/*.schema.json，
# tests/test_bridge_contract.py 再用 AST 扫实现代码，三方（代码/声明/生成物）任一漂移即红。
# 声明表放 core 而非 tools：运行期可读、生产进程不依赖仓库工具目录。
# ---------------------------------------------------------------------------

def _load_bridge_contract():
    """按路径加载声明表：纯标准库、不 import 项目包（CI 零依赖直接跑）。"""
    path = PACK / "core" / "bridge_contract.py"
    spec = importlib.util.spec_from_file_location("maaracing_bridge_contract", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载桥参数声明表：{path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_BRIDGE_CONTRACT = _load_bridge_contract()

# 三张表沿用旧名与旧形状：本模块下游与测试都按这些名字取用。
RECOGNIZER_PARAM_KEYS: dict[str, set[str]] = _BRIDGE_CONTRACT.recognizer_param_keys()
ACTION_PARAM_KEYS: dict[str, set[str]] = _BRIDGE_CONTRACT.action_param_keys()
NESTED_PARAM_KEYS: dict[tuple[str, str], set[str]] = _BRIDGE_CONTRACT.nested_param_keys()


def _unknown_keys(param: dict, allowed: set[str]) -> list[str]:
    return sorted(k for k in param if k not in allowed)


def param_key_checks(graph: dict) -> list[str]:
    """校验器第 11 条：桥的参数键必须是代码实际读取的那些（拼错即静默失效）。"""
    problems: list[str] = []
    for name, node in graph.items():
        if not isinstance(node, dict):
            continue
        for reco_name, param in custom_recognitions(node):
            if not isinstance(reco_name, str) or not reco_name:
                continue
            allowed = RECOGNIZER_PARAM_KEYS.get(reco_name)
            if allowed is None:
                problems.append(
                    f"{name}: 未注册的识别器 {reco_name!r}（已知："
                    f"{'/'.join(sorted(RECOGNIZER_PARAM_KEYS))}）——键白名单无从校验")
                continue
            bad = _unknown_keys(param, allowed)
            if bad:
                problems.append(
                    f"{name}: {reco_name} 不认识这些键 {bad}（允许 "
                    f"{sorted(allowed)}）——框架原样吞掉，真机上表现为「改了没反应」")
            for (owner, sub), sub_allowed in NESTED_PARAM_KEYS.items():
                if owner != reco_name:
                    continue
                block = param.get(sub)
                if isinstance(block, dict):
                    bad_sub = _unknown_keys(block, sub_allowed)
                    if bad_sub:
                        problems.append(
                            f"{name}: {reco_name}.{sub} 不认识这些键 {bad_sub}"
                            f"（允许 {sorted(sub_allowed)}）")

        if action_type(node) != "Custom":
            continue
        act_name, param = custom_action(node)
        if act_name is None:
            continue
        allowed = ACTION_PARAM_KEYS.get(act_name)
        if allowed is None:
            problems.append(
                f"{name}: 未注册的动作 {act_name!r}（已知："
                f"{'/'.join(sorted(ACTION_PARAM_KEYS))}）——键白名单无从校验")
            continue
        bad = _unknown_keys(param, allowed)
        if bad:
            problems.append(
                f"{name}: {act_name} 不认识这些键 {bad}（允许 {sorted(allowed)}）"
                f"——框架原样吞掉，真机上表现为「改了没反应」")
        for (owner, sub), sub_allowed in NESTED_PARAM_KEYS.items():
            if owner != act_name:
                continue
            block = param.get(sub)
            if isinstance(block, dict):
                bad_sub = _unknown_keys(block, sub_allowed)
                if bad_sub:
                    problems.append(
                        f"{name}: {act_name}.{sub} 不认识这些键 {bad_sub}"
                        f"（允许 {sorted(sub_allowed)}）")
    return problems


def validate_graph(full: dict) -> tuple[list[str], list[str]]:
    """校验器 1/5 条（引用闭合、死胡同/不可达）+ 第 6 条（疑似重复识别）。

    next/on_error 元素兼容字符串与对象形式 NodeAttr（{"name": ..., "jump_back": ...}）。
    """
    problems: list[str] = []
    for name, n in full.items():
        for key in ("next", "on_error"):
            for r in n.get(key) or []:
                ref = ref_name(r)
                if ref is None:
                    problems.append(f"{name}: {key} 元素形态非法 {r!r}")
                elif ref not in full:
                    problems.append(f"{name}: {key} 悬空引用 {ref}")
    # And/Or 按名子项：框架加载期不校验（实测放行），运行期才静默判该 Or 未命中，
    # 所以闭合只能在这里做——这是"把识别规格改成引用"的前提闸门。
    for name, n in full.items():
        for ref in and_or_refs(n):
            hint = "（And/Or 子项按字面节点名解析，[Anchor] 晚绑定在此不可用）" \
                if ref.startswith("[Anchor]") else ""
            if ref not in full:
                problems.append(f"{name}: And/Or 子项悬空引用 {ref}{hint}")
        anch = n.get("anchor")
        if isinstance(anch, dict):
            for a_key, target in anch.items():
                if isinstance(target, str) and target and target not in full:
                    problems.append(f"WARN {name}.anchor[{a_key}] 指向不存在的节点 {target}")
    entries = [n for n, d in full.items() if att(d).get("_entry")]
    if not entries:
        problems.append("无 attach._entry 入口节点")
    seen: set[str] = set()
    dq = list(entries)
    while dq:
        cur = dq.pop()
        if cur in seen:
            continue
        seen.add(cur)
        for r in full.get(cur, {}).get("next") or []:
            name = ref_name(r)
            if name:
                dq.append(name)
    # 纯锚点节点（attach._anchor_only）= 只被引用的识别规格容器，自身不参与路由。
    # 「沿 next 可达」和「有出口」两条对它没有意义，故豁免；取而代之硬要求它**必须
    # 被消费到**——消费通道有两种：① 图内按名引用（And/Or 子项 / anchor value /
    # next 表）；② 模块代码按节点名直驱（post_task/等待，如 speedrush 驾驶页锚点），
    # 这条通道图级分析不可见，靠 attach._module_driven 显式声明。两样都没有就是
    # 孤儿真源（历史上那张 hall_race_btn.png 就是这么躺着的）。
    anchors = {n for n, d in full.items() if att(d).get("_anchor_only")}
    unreachable = sorted(set(full) - seen - anchors)
    for u in unreachable:
        problems.append(f"WARN 入口不可达: {u}")
    referenced: set[str] = set()
    for n in full.values():
        referenced.update(all_name_refs(n))
    for name in sorted(anchors):
        n = full[name]
        if n.get("next") or n.get("on_error"):
            problems.append(f"{name}: 标了 attach._anchor_only 却带 next/on_error —— "
                            f"纯锚点必须零路由，否则搬进通用层时会点名业务层")
        if name not in referenced and not att(n).get("_module_driven"):
            problems.append(f"{name}: attach._anchor_only 但无任何节点引用它 —— "
                            f"纯锚点没人抄就是孤儿真源（模块直驱请声明 attach._module_driven）")
    for name, n in full.items():
        a = att(n)
        if a.get("_anchor_only"):
            continue
        if (not n.get("next") and not n.get("on_error")
                and not a.get("_dwell") and not a.get("_policy_loop")
                and not a.get("_end")):
            problems.append(f"WARN 无出口节点: {name}")
    # 第 6 条：疑似重复识别——**不同基锚**共用同一模板集才报（链复制/dwell 信号
    # 内联与基节点同模板属结构性复制，去基名后自然合并，不告警）。
    def _base_name(nm: str) -> str:
        return nm.split(".r", 1)[0]
    tpl_seen: dict[frozenset, set[str]] = {}
    for name, n in full.items():
        # dwell/confirm/boot 的模板是锚点信号的结构性内联副本（boot = 起跑汇聚，
        # 按设计内联全 stage 信号），不参与重复判定；真正该报的是不同基锚之间共用同一模板。
        if att(n).get("_dwell") or att(n).get("_boot") or ".__confirm." in name:
            continue
        p_list = custom_reco_params(n)
        for p in p_list:
            if p.get("templates"):
                tpl_seen.setdefault(frozenset(p["templates"]), set()).add(_base_name(name))
    for tpls, holders in sorted(tpl_seen.items(), key=lambda kv: -len(kv[1])):
        if len(holders) > 1:
            problems.append(f"WARN 重复识别 {'+'.join(sorted(tpls))} 跨锚点: {sorted(holders)}")
    return [p for p in problems if not p.startswith("WARN")], \
           [p for p in problems if p.startswith("WARN")]


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def cross_checks(graph: dict, policy: dict) -> list[str]:
    """图↔policy 数据面交叉一致（errors 语义：引用不存在的名字 = 运行期静默失效）。"""
    problems: list[str] = []
    spec = policy["perception"]["spec"]
    defs = policy["perception"]["stages"]["definitions"]
    for s, d in defs.items():
        for a in d.get("active") or []:
            if a not in spec:
                problems.append(f"stages.{s}.active 引用不存在锚点 {a}")
        for o in d.get("ocr") or []:
            if o not in spec:
                problems.append(f"stages.{s}.ocr 引用不存在锚点 {o}")
    for tr in policy["perception"].get("transitions") or []:
        if tr.get("on") not in spec:
            problems.append(f"transitions.on 引用不存在锚点 {tr.get('on')}")
    for g in policy["perception"]["stages"].get("global_anchors") or []:
        if g not in spec:
            problems.append(f"global_anchors 引用不存在锚点 {g}")
    # P4c：spec 锚点 colorspace 只认引擎实现的三值（缺省=rgb 合法）
    for a_name, a in spec.items():
        cs = a.get("colorspace")
        if cs is not None and cs not in ("gray", "rgb"):
            problems.append(f"spec.{a_name}.colorspace 非法值 {cs!r}（可选 gray/rgb）")
    # 图 dwell 的 attach._signals（合格式锚点名）必须能在对应数据面或图中解释
    for name, n in graph.items():
        for sig in att(n).get("_signals") or []:
            short = sig.split(".", 1)[-1]
            if short not in spec and sig not in graph:
                problems.append(f"{name}.attach._signals 引用不存在锚点 {sig}")
    return problems


# 两面同义字段的配对（图侧 Custom 识别参数键 ↔ spec 锚点键）
FACE_FIELDS = (("rect", "rect"), ("threshold", "threshold"),
               ("arbitration", "arbitration"), ("mode", "kind"),
               ("colorspace", "colorspace"))


def _face_norm(field: str, val: Any) -> Any:
    """两面同义值归一：rect 收 6 位小数；colorspace 缺省两侧同为 rgb（图侧引擎读
    `p.get("colorspace", "rgb")`，spec 侧本校验器第 4 条认缺省 rgb 合法）。"""
    if field == "rect" and isinstance(val, list) and len(val) == 4:
        return tuple(round(float(x), 6) for x in val)
    if field == "colorspace" and val is None:
        return "rgb"
    return val


def anchor_face_checks(graph: dict, policy: dict) -> tuple[list[str], list[str]]:
    """图 ↔ 数据面「同一条识别规格必须同一张照片」。

    连接键 = templates 集合，不靠节点名与 spec 名的字面巧合（图侧节点名带
    `.r<路线>.<序号>` 链复制后缀，spec 侧是裸锚点名）。同一条规格在图侧会被多处持有
    （互斥模板族由五个回合 dwell 共享、入口锚点与其 dwell 各持一份），本闸先保证
    "抄的都是同一张"，收敛重复是下一步的事。

    分级：rect/threshold/arbitration/mode/colorspace 任一面不等 = 双真源已分叉 → error；
    图侧有、spec 查无此模板集 → error（从此无从比对，等于新开一条无闸规格）。
    colorspace 的口径 2026-09-11 从告警升为拦：定案「默认 gray，灰度拉不开差距才转
    rgb」，盘上两处不一致（round_big_banner、result_banner）已按此统一，两面零分叉。

    例外：attach._graph_only 的节点声明「这条识别规格只在图侧跑、检测面没有对应物」，
    不参与比对。页面/障碍态判据（待机聊天框、控制器弹窗前景）属于此类——它们进检测面
    反而会被阶段裁剪与优先级抢判。豁免靠显式声明，不靠模板恰好查无。
    """
    spec = policy["perception"]["spec"]
    by_tpl: dict[frozenset, list[str]] = {}
    for a_name, a in spec.items():
        tpls = a.get("templates")
        if isinstance(tpls, list) and tpls:
            by_tpl.setdefault(frozenset(tpls), []).append(a_name)

    graph_face: dict[frozenset, list[tuple[str, dict]]] = {}
    for n_name, node in sorted(graph.items()):
        if att(node).get("_graph_only"):
            continue
        for _cn, p in custom_recognitions(node):
            tpls = p.get("templates")
            if isinstance(tpls, list) and tpls:
                graph_face.setdefault(frozenset(tpls), []).append((n_name, p))

    errs: list[str] = []
    warns: list[str] = []
    for tpls, holders in sorted(graph_face.items()):
        label = "+".join(sorted(tpls))
        matched = by_tpl.get(tpls, [])
        if not matched:
            errs.append(f"图侧规格 {label} 在 policy spec 无登记（持有节点 "
                        f"{sorted(h for h, _ in holders)}）→ 两面无从比对")
            continue
        if len(matched) > 1:
            warns.append(f"WARN 模板集 {label} 对应多个 spec 锚点 {sorted(matched)}，"
                         "跳过逐字段比对")
            continue
        a_name, a = matched[0], spec[matched[0]]
        for n_name, p in holders:
            for g_key, a_key in FACE_FIELDS:
                g_v = _face_norm(g_key, p.get(g_key))
                a_v = _face_norm(g_key, a.get(a_key))
                if g_v != a_v:
                    errs.append(f"{a_name} 两面不一致: 图({n_name}).{g_key}={g_v!r} "
                                f"spec.{a_key}={a_v!r}")
    return errs, warns


def rect_checks(graph: dict, policy: dict | None = None) -> list[str]:
    """校验器第 3 条：两面一切 `rect`/`roi`/`box` 几何字段——4 元数值、值域
    [0,1]、x1<x2 / y1<y2（归一化矩形统一形；越界 rect 运行时静默错区）。

    policy 可缺省：几何合法性本身与 policy 无关，图侧可全量单独过闸
    （多模块合并图中无 policy 的模块节点也要验几何）。"""
    errs: list[str] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("rect", "roi", "box"):
                    label = f"{path}.{k}"
                    if not (isinstance(v, list) and len(v) == 4
                            and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)):
                        errs.append(f"{label} 必须是 4 元数值数组：{v!r}")
                        continue
                    if any(not 0.0 <= float(x) <= 1.0 for x in v):
                        errs.append(f"{label} 值越出 [0,1]：{v!r}")
                    elif not (v[0] < v[2] and v[1] < v[3]):
                        errs.append(f"{label} 必须满足 x1<x2 且 y1<y2：{v!r}")
                else:
                    walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, item in enumerate(node):
                walk(item, f"{path}[{i}]")

    walk(graph, "graph")
    walk(policy or {}, "policy")
    return errs


FRAME_W, FRAME_H = 1280, 720
# 模板搜索区的最小边距（px/侧，720p 设计分辨率）：归一化 4 位小数在 720p 上取整
# 截断能把边距吃掉 1px，零边距则对 1px 漂移零容忍。
ROI_MIN_MARGIN_PX = 2


def _png_size(path: Path) -> tuple[int, int] | None:
    """读 PNG IHDR 拿尺寸（静态校验不起 opencv）；不可解析返回 None。"""
    try:
        with path.open("rb") as f:
            head = f.read(24)
    except OSError:
        return None
    if head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def _template_image_dirs(origin_file: Path | None) -> list[Path]:
    """节点来源文件对应的模板目录，按运行期搜索顺序：core 主目录 → 来源插件/启动链目录。

    顺序必须与 `NavGraph.image_dirs` 一致（core 先，`add_plugin()` 依次追加）：
    这里只回答引用能否解析、尺寸是否容得下，同名文件命中谁由运行期装配决定。
    """
    dirs: list[Path] = [PACK / "core" / "resources" / "image"]
    if origin_file is not None:
        dirs.append(origin_file.parent.parent / "image")
        dirs.append(origin_file.parent / "image")
    seen: list[Path] = []
    for d in dirs:
        if d.is_dir() and d not in seen:
            seen.append(d)
    return seen


def _resolve_template(name: str, dirs: list[Path]) -> Path | None:
    for d in dirs:
        p = d / name
        if p.is_file():
            return p
    return None


def template_fit_checks(graph: dict, origin: dict) -> list[str]:
    """校验器第 8 条：模板搜索区必须以 ≥2px 边距容纳模板（720p 设计分辨率）。

    实证缺陷（2026-11-21 真机）：rect 归一化 4 位小数在 720p 取整截断，多个节点
    的搜索区比模板小 1px 或零边距——模板在窗内凑不出来，多尺度只能缩档凑合，
    0.995 分的按钮实测只剩 0.59，运行期表现为「按钮明明在却永远识别未命中」。
    settle 规格与识别同源复制，一并检查。
    """
    errs: list[str] = []
    for name, node in sorted(graph.items()):
        specs: list[tuple[str, dict]] = []
        rp = (node.get("recognition") or {}).get("param") or {}
        crp = rp.get("custom_recognition_param")
        if isinstance(crp, dict):
            specs.append(("recognition", crp))
        ap = ((node.get("action") or {}).get("param") or {})
        cap = ap.get("custom_action_param")
        if isinstance(cap, dict) and isinstance(cap.get("settle"), dict) \
                and cap["settle"].get("templates"):
            specs.append(("settle", cap["settle"]))
        for label, spec in specs:
            templates = [t for t in spec.get("templates") or [] if isinstance(t, str)]
            rect = spec.get("rect")
            if not templates or not (isinstance(rect, list) and len(rect) == 4):
                continue
            dirs = _template_image_dirs(origin.get(name))
            rx1, ry1, rx2, ry2 = (float(v) for v in rect)
            rw, rh = (rx2 - rx1) * FRAME_W, (ry2 - ry1) * FRAME_H
            for t in templates:
                path = _resolve_template(t, dirs)
                if path is None:
                    errs.append(f"{name}.{label}: 模板 {t} 在模板目录中不存在")
                    continue
                size = _png_size(path)
                if size is None:
                    errs.append(f"{name}.{label}: 模板 {t} 不是可解析的 PNG")
                    continue
                tw, th = size
                if rw < tw + 2 * ROI_MIN_MARGIN_PX or rh < th + 2 * ROI_MIN_MARGIN_PX:
                    errs.append(
                        f"{name}.{label}: 搜索区 {round(rw)}x{round(rh)} 未以 "
                        f"≥{ROI_MIN_MARGIN_PX}px/侧容纳模板 {t} {tw}x{th}"
                        "（截断边距会让模板在窗内凑不出来，见本条 docstring 实证）")
    return errs


def stage_face_checks(graph: dict, policy: dict) -> list[str]:
    """页面清单三方等集（防脱钩机检，2026-09-13）。

    同一条「这张图有哪些页面」的事实有三处声明：dwell 的 `attach._stage`（图侧声明位）、
    policy stages.order（清单与显示顺序）、stages.definitions（每页的感知配置）。
    协议层不校验它们一致，漏改任一处都是静默漂移——实证：a1a6424 新增两条 dwell
    （待机/控制器指引弹窗）时阶段表仍是 13 项，新页面在 GUI 无处可显。

    闸口径：
    1. 每个 `_dwell` 节点必须有非空 `attach._stage`，且值全局唯一——两页同名会让
       阶段清单与图侧声明无法对应。
    2. {dwell._stage} 与 stages.order 互为等集（多一页/少一页都判错）。
    3. stages.definitions 键集 = stages.order（新页可 active 为空，但 active 为空 +
       无 transitions 入边 = 该页运行时永远判不出，由第 4 条拦）。
    4. order 里每一页都必须有至少一条 `transitions` 入边（`to` 指向它），否则它是
       「清单上有、检测器认不出」的死格——阶段显示会永远跳过这一格。

    注：`_stage` 只是声明位，运行期的阶段真源是 detector 的锚点判定；本闸防的是
    声明与清单脱钩，不是让图侧参与判定。
    """
    problems: list[str] = []
    stages = policy["perception"]["stages"]
    order = list(stages.get("order") or [])
    defs = stages.get("definitions") or {}
    rounds = tuple(s for s in order if s.startswith("第") and "回合" in s)
    declared_targets: set[str] = set()
    for tr in policy["perception"].get("transitions") or []:
        to = tr.get("to")
        if to in ("$round", "same"):
            declared_targets.update(rounds)   # 回合页由 detector 按横幅号实例化
        elif to is not None:
            declared_targets.add(to)

    seen: dict[str, str] = {}
    for name, node in sorted(graph.items()):
        if not att(node).get("_dwell"):
            continue
        stage = att(node).get("_stage")
        if not isinstance(stage, str) or not stage.strip():
            problems.append(f"{name} 是 dwell 但缺非空 attach._stage（图侧页面声明位）")
            continue
        if stage in seen:
            problems.append(f"_stage 重名：{name} 与 {seen[stage]} 都声明「{stage}」")
        seen[stage] = name

    if len(order) != len(set(order)):
        problems.append("stages.order 含重复项")
    declared = set(seen)
    if declared != set(order):
        problems.append(
            "dwell _stage 与 stages.order 不等集"
            f"（只在图: {sorted(declared - set(order))}；只在 order: {sorted(set(order) - declared)}）"
        )
    if set(defs) != set(order):
        problems.append(
            "stages.definitions 键集与 stages.order 不等"
            f"（只在 definitions: {sorted(set(defs) - set(order))}；"
            f"只在 order: {sorted(set(order) - set(defs))}）"
        )
    undetectable = sorted(s for s in order if s not in declared_targets)
    if undetectable:
        problems.append(
            f"order 这些页面无 transitions 入边，运行时永远判不出: {undetectable}"
        )
    return problems


def page_checks(policy: dict) -> list[str]:
    """页面归属闭合（校验器第 9 条，2026-09-15）。

    口径：锚点与阶段的 `page` 是 ROI Studio 编辑器侧的**视觉页分组**真源
    （分组展示 + 新增锚点 E09 校验消费）；运行时的「阶段 → 信号/锚点」归属
    唯一真源是 stages.definitions[*].active/ocr（ADR-0002 真源单一）。
    两条语义轴允许交叉——同一视觉页可服务多个语义阶段（实证：中标结算与
    领取分红是同一张结算页的两个状态，共用 settle_* 信号族），所以本闸不要求
    「信号 page == 所在阶段 page」，只锁分组闭合三件事：

    1. 每个 spec 锚点必须有非空 page（Studio 侧 E09 的事后回锁：E09 只拦新增，
       不锁历史数据与手改 JSON）；
    2. 每个 stage definition 必须有非空 page；
    3. 凡被阶段表（active/ocr）、global_anchors 或 transitions.on 引用的锚点，
       其 page 必须落在 stage page 集内——引用不得逃逸到未定义页面。
       不被任何阶段表/转移引用的惰性锚点（module 直读 spec，如 egg_task 族）
       可用独立页面，不受 3 约束。
    """
    problems: list[str] = []
    spec = policy["perception"]["spec"]
    stages = policy["perception"]["stages"]
    defs = stages.get("definitions") or {}
    stage_pages = {d.get("page") for d in defs.values() if d.get("page")}
    for s, d in defs.items():
        if not d.get("page"):
            problems.append(f"stages.definitions.{s}：缺 page（stage 侧页面声明位）")
    for a_name, a in spec.items():
        if not a.get("page"):
            problems.append(f"spec.{a_name}：缺 page（Studio 分组/E09 依赖）")
    referenced: set[str] = set(stages.get("global_anchors") or [])
    for d in defs.values():
        referenced |= set(d.get("active") or []) | set(d.get("ocr") or [])
    for tr in policy["perception"].get("transitions") or []:
        if tr.get("on"):
            referenced.add(tr["on"])
    for a_name in sorted(referenced & set(spec)):
        p = spec[a_name].get("page")
        if p and p not in stage_pages:
            problems.append(
                f"spec.{a_name}：被阶段表/转移引用，但 page {p!r} 不在 stage page 集 "
                f"{sorted(stage_pages)}（引用不得逃逸到未定义页面）"
            )
    return problems


def and_or_shape_checks(graph: dict) -> list[str]:
    """校验器第 10 条：And/Or 子项的写法与参数有效性（2026-11-30 离线实测，maafw 5.12.3）。

    两条都是「写了不报错、行为却不是你要的」那一类，只能在这里拦：

    1. **内联子项必须写成节点形态**（含 `recognition` 键）。写成更自然的
       `{"type": "Custom", "param": {...}}` 时框架不报错、不告警，把它当默认节点解析，
       退化成 `DirectHit`——实测返回 `hit=True box=(0, 0, 1280, 720)`，即**全屏永远命中**。
       名字拼错反而安全（框架报找不到节点、判不命中），所以这条比引用闭合更该硬拦。
    2. **`Or` 上不要写 `box_index`**。Or 命中第一个子项即停，`sub_results` 里只有那一项，
       实测 `box_index=0` 与 `1` 得到同一个框——参数不产生任何效果，只有 `And`
       （全部子项都跑）才用它选输出框。
    """
    problems: list[str] = []

    def check(where: str, holder: dict) -> None:
        reco = holder.get("recognition")
        if isinstance(reco, str):              # v1 平铺：子项与参数在节点顶层
            rtype, param = reco, holder
        elif isinstance(reco, dict):           # v2 归一
            rtype, param = reco.get("type"), (reco.get("param") or {})
        else:
            return
        if rtype not in ("Or", "And"):
            return
        key = "any_of" if rtype == "Or" else "all_of"
        children = param.get(key) or []
        if not isinstance(children, list):
            problems.append(f"{where}: {rtype}.{key} 必须是数组")
            return
        for i, child in enumerate(children):
            if isinstance(child, str):
                continue
            if not isinstance(child, dict):
                problems.append(f"{where}: {rtype}.{key}[{i}] 既不是节点名也不是内联识别对象：{child!r}")
                continue
            if "recognition" not in child:
                problems.append(
                    f"{where}: {rtype}.{key}[{i}] 内联子项缺 `recognition` 键——框架会把它当默认节点"
                    f"解析并退化成 DirectHit，实测返回全屏命中 (0,0,1280,720) 且不报错")
                continue
            # 嵌套的组合（如 And 内联的 Or）同样要过这两条：全屏 DirectHit 的风险
            # 与在顶层完全一样，只是藏在更深一层。
            check(f"{where}.{key}[{i}]", child)
        if rtype == "Or" and "box_index" in param:
            problems.append(
                f"{where}: Or 上写了 box_index——Or 命中首个子项即停，该参数不改变结果框"
                f"（实测 box_index=0/1 同框），要选输出框请用 And")

    for name, node in graph.items():
        if isinstance(node, dict):
            check(name, node)
    return problems


def advance_blocklist_checks(graph: dict) -> list[str]:
    """校验器第 12 条：`MaaRM_Advance` 节点不得自带 `blocklist`。

    黑名单是误点防护里唯一「宁可流程过不去」的筛子，真源只有一处
    （`core/advance.py` 的 `DEFAULT_BLOCKLIST`）。节点里写一份旧词表会**整体覆盖**
    默认值：2026-11-30 的两个生产节点就带着扩容前的 12 词版本，把「续费 / 解锁 /
    兑换」这类新增条目全部作废，而校验器当时全绿。需要更多词就补默认值（全局生效），
    不要在节点里各自维护一份。
    """
    problems: list[str] = []
    for name, node in graph.items():
        if not isinstance(node, dict):
            continue
        for reco_name, param in custom_recognitions(node):
            if reco_name == "MaaRM_Advance" and "blocklist" in param:
                problems.append(
                    f"{name}: MaaRM_Advance 自带 blocklist——它会覆盖 DEFAULT_BLOCKLIST，"
                    f"新增的高风险词条全部失效。删掉这个键改用默认值；需要更多词就补 "
                    f"core/advance.py 的 DEFAULT_BLOCKLIST")
    return problems


# ---------------------------------------------------------------------------
# 第 13 条：模板识别件准入登记（2026-12-01）
#
# 为什么需要：用模板识别本身没有错，错在「谁都能随手加一张图，而没人知道为什么用图」。
# 换肤、改文案、分辨率微调都会让图失效，失效时校验器一片绿——它只保证图自洽，不保证
# 判据选对了载体。所以把「这张图在这个节点以什么身份出现」变成必须写下的登记：
#   · 文件级：这张 PNG 是无字图形（icon）、结构锚点（structural），还是带字控件（text_btn）。
#   · 站点级：节点 × 文件 × 用途（识别 reco / 点击后等待 settle / 反误点护栏 guard），
#     一处一条；同一张图在同一节点既做识别又做等待，就要登记两条。
# 判据是三元组本身，不是「节点名登记过」——给已登记节点追加第三张图，或在它的内联
# 子项里新塞一个模板，都会落到一条没登记的站点上，当场红。
# 带字模板走独立台账 TEXT_BTN_DEBT：带字控件理论上该用文字判据，现状用图是欠账，台账
# 只许删不许加（新增带字模板必须先在计划里排批次）。存量受 ADR-0029 冻结——已真机验证
# 的链不回头改造，台账保持不动即可，不构成「必须立刻迁移」的压力。
# settle 用同一张图时由站点登记一并管，不重复计入台账（迁移时识别与等待成对处理）。
# ---------------------------------------------------------------------------

TEMPLATE_KINDS = frozenset({"icon", "structural", "text_btn"})
TEMPLATE_USES = frozenset({"reco", "settle", "guard", "module"})
# 模板搜索区面积上限（归一化）：搜索区越大，同形元素混进来的概率越高，命中分也越容易被
# 背景稀释。现有最大 0.58 是「奖励」弹窗标题（整行文字，需要横向余量），故上限设为 0.6。
TEMPLATE_ROI_MAX_AREA = 0.6

# 模块侧判据集：不在 pipeline 图里、由模块代码在自己控制环里按拍直接跑的模板判据。
# 键是相对 PACK 的资源文件，值是载体名（登记表与台账用它当「谁在用」）。
# 屏幕事实必须落数据真源，闸门才看得见它——纯 Python 字面量是闸门的盲区，所以正解是
# 消灭字面量，而不是给盲区开一个登记位（2026-12-01 定）。
MODULE_SIGNAL_FILES: dict[str, str] = {
    "plugins/infinite_drive/resources/policy/drive_signals.json": "infinite_drive.driving",
    "plugins/motorcade/resources/calibration/shop_scan.json": "motorcade.shop",
}

# 文件名 → 选型分类。icon = 图形本身承载语义（箭头/叉/齿轮）；structural = 靠「位置 + 外观」
# 成立的结构锚点；text_btn = 图里是可读文字，本可用文字判据（计入台账）。
TEMPLATE_FILE_KINDS: dict[str, str] = {
    "common_back.png": "icon",
    "common_close_dark.png": "icon",
    "common_close_light.png": "icon",
    "common_home.png": "icon",
    "common_popup_reward_title.png": "text_btn",
    "inf_car_confirm_btn.png": "text_btn",
    "inf_card_select_btn.png": "text_btn",
    "inf_career_award.png": "text_btn",
    "inf_drive_gear.png": "icon",
    "inf_drive_score_rate.png": "text_btn",
    "inf_event_hint.png": "text_btn",
    "inf_exit_cancel_btn.png": "text_btn",
    "inf_exit_confirm_btn.png": "text_btn",
    "inf_fun_card.png": "text_btn",
    "inf_giveup_continue_btn.png": "text_btn",
    "inf_giveup_round_btn.png": "text_btn",
    "inf_hall_race_btn.png": "icon",
    "inf_level_challenge_btn.png": "text_btn",
    "inf_rank_fun_tab.png": "text_btn",
    "inf_result_next_btn.png": "structural",
    "inf_result_score_label.png": "text_btn",
    "inf_setting_exit_btn.png": "text_btn",
    "inf_setting_resume_btn.png": "text_btn",
    "inf_start_challenge_btn.png": "text_btn",
    "inf_store_banner.png": "text_btn",
    "motorcade_visit_upgrade_arrow.png": "icon",
    "startup_hall_manager_icon.png": "icon",
    "startup_hall_race_btn.png": "icon",
    "startup_login_engine_start.png": "text_btn",
}

# 节点 → 使用点。一处一登记；同图同节点两种用途要写两条（漏写 settle 是最常见的静默漂移）。
TEMPLATE_SITES: dict[str, tuple[tuple[str, str], ...]] = {
    "infinite_drive.__confirm.事件介绍": (("inf_event_hint.png", "reco"),),
    "infinite_drive.__confirm.准备页": (("inf_start_challenge_btn.png", "reco"),),
    "infinite_drive.__confirm.卡牌选择": (("inf_card_select_btn.png", "reco"),),
    "infinite_drive.__confirm.商店横幅": (("inf_store_banner.png", "reco"),),
    "infinite_drive.__confirm.娱乐玩法页": (("inf_fun_card.png", "reco"),),
    "infinite_drive.__confirm.放弃确认框": (("inf_giveup_continue_btn.png", "reco"),),
    "infinite_drive.__confirm.模式页": (("inf_career_award.png", "reco"),),
    "infinite_drive.__confirm.比赛页": (("inf_rank_fun_tab.png", "reco"),),
    "infinite_drive.__confirm.结算页": (("inf_result_score_label.png", "reco"),),
    "infinite_drive.__confirm.设置页": (("inf_setting_exit_btn.png", "reco"),),
    "infinite_drive.__confirm.退出确认框": (("inf_exit_confirm_btn.png", "reco"),),
    "infinite_drive.__confirm.选车页": (("inf_car_confirm_btn.png", "reco"),),
    "infinite_drive.提前退出.点取消": (("inf_exit_cancel_btn.png", "reco"),
                                     ("inf_exit_cancel_btn.png", "settle")),
    "infinite_drive.提前退出.点确认退出": (("inf_exit_confirm_btn.png", "reco"),
                                        ("inf_exit_confirm_btn.png", "settle")),
    "infinite_drive.提前退出.点继续": (("inf_setting_resume_btn.png", "reco"),
                                     ("inf_setting_resume_btn.png", "settle")),
    "infinite_drive.提前退出.点退出": (("inf_setting_exit_btn.png", "reco"),
                                     ("inf_setting_exit_btn.png", "settle")),
    "infinite_drive.提前退出.点齿轮": (("inf_drive_gear.png", "reco"),
                                     ("inf_drive_gear.png", "settle")),
    "infinite_drive.点下一关": (("inf_result_next_btn.png", "reco"),
                              ("inf_result_next_btn.png", "settle")),
    "infinite_drive.点关卡挑战": (("inf_level_challenge_btn.png", "reco"),
                              ("inf_level_challenge_btn.png", "settle")),
    "infinite_drive.点娱乐玩法": (("inf_rank_fun_tab.png", "reco"),
                              ("inf_rank_fun_tab.png", "settle")),
    "infinite_drive.点开始挑战": (("inf_start_challenge_btn.png", "reco"),
                              ("inf_start_challenge_btn.png", "settle")),
    "infinite_drive.点放弃本轮": (("inf_giveup_round_btn.png", "reco"),
                              ("inf_giveup_round_btn.png", "settle")),
    "infinite_drive.点极速狂飙卡片": (("inf_fun_card.png", "reco"),
                                  ("inf_fun_card.png", "settle")),
    "infinite_drive.点比赛": (("inf_hall_race_btn.png", "reco"),
                            ("inf_hall_race_btn.png", "settle")),
    "infinite_drive.点继续放弃": (("inf_giveup_continue_btn.png", "reco"),
                              ("inf_giveup_continue_btn.png", "settle")),
    "infinite_drive.选卡.r1": (("inf_card_select_btn.png", "reco"),),
    "infinite_drive.选卡.r2": (("inf_card_select_btn.png", "reco"),),
    "infinite_drive.选卡.r3": (("inf_card_select_btn.png", "reco"),),
    "infinite_drive.选车.r1": (("inf_car_confirm_btn.png", "reco"),),
    "infinite_drive.选车.r2": (("inf_car_confirm_btn.png", "reco"),
                             ("inf_car_confirm_btn.png", "settle")),
    # 模块侧：驾驶页每拍的「还在驾驶页」判据（不在图里，跑在控制环内）
    "infinite_drive.driving": (("inf_drive_gear.png", "module"),
                              ("inf_drive_score_rate.png", "module")),
    "motorcade.__confirm.经营主页": (("common_back.png", "reco"),),
    "motorcade.升级箭头门": (("motorcade_visit_upgrade_arrow.png", "reco"),),
    "startup.anchor.hall_manager": (("startup_hall_manager_icon.png", "reco"),),
    "startup.login.engine_start": (("startup_login_engine_start.png", "reco"),),
    "startup.spec.back": (("common_back.png", "reco"),),
    "startup.spec.close_x": (("common_close_dark.png", "reco"),
                             ("common_close_light.png", "reco")),
    "startup.spec.home": (("common_home.png", "reco"),),
    "startup.spec.race_btn": (("startup_hall_race_btn.png", "reco"),),
    "startup.spec.reward_title": (("common_popup_reward_title.png", "reco"),),
}

# 带字模板存量台账（键 = 节点|文件）：只许删不许加。条目消失即说明该处已迁移，必须同步
# 删行，棘轮才会收紧。只记识别用途——settle 用同一张图，迁移时按 I4 成对处理。
TEXT_BTN_DEBT: frozenset[str] = frozenset({
    "infinite_drive.__confirm.事件介绍|inf_event_hint.png",
    "infinite_drive.__confirm.准备页|inf_start_challenge_btn.png",
    "infinite_drive.__confirm.卡牌选择|inf_card_select_btn.png",
    "infinite_drive.__confirm.商店横幅|inf_store_banner.png",
    "infinite_drive.__confirm.娱乐玩法页|inf_fun_card.png",
    "infinite_drive.__confirm.放弃确认框|inf_giveup_continue_btn.png",
    "infinite_drive.__confirm.模式页|inf_career_award.png",
    "infinite_drive.__confirm.比赛页|inf_rank_fun_tab.png",
    "infinite_drive.__confirm.结算页|inf_result_score_label.png",
    "infinite_drive.__confirm.设置页|inf_setting_exit_btn.png",
    "infinite_drive.__confirm.退出确认框|inf_exit_confirm_btn.png",
    "infinite_drive.__confirm.选车页|inf_car_confirm_btn.png",
    "infinite_drive.提前退出.点取消|inf_exit_cancel_btn.png",
    "infinite_drive.提前退出.点确认退出|inf_exit_confirm_btn.png",
    "infinite_drive.提前退出.点继续|inf_setting_resume_btn.png",
    "infinite_drive.提前退出.点退出|inf_setting_exit_btn.png",
    "infinite_drive.点关卡挑战|inf_level_challenge_btn.png",
    "infinite_drive.点娱乐玩法|inf_rank_fun_tab.png",
    "infinite_drive.点开始挑战|inf_start_challenge_btn.png",
    "infinite_drive.点放弃本轮|inf_giveup_round_btn.png",
    "infinite_drive.点极速狂飙卡片|inf_fun_card.png",
    "infinite_drive.点继续放弃|inf_giveup_continue_btn.png",
    "infinite_drive.选卡.r1|inf_card_select_btn.png",
    "infinite_drive.选卡.r2|inf_card_select_btn.png",
    "infinite_drive.选卡.r3|inf_card_select_btn.png",
    "infinite_drive.选车.r1|inf_car_confirm_btn.png",
    "infinite_drive.选车.r2|inf_car_confirm_btn.png",
    "infinite_drive.driving|inf_drive_score_rate.png",
    "startup.login.engine_start|startup_login_engine_start.png",
    "startup.spec.reward_title|common_popup_reward_title.png",
})


def template_refs_in_json(path: Path) -> list[str]:
    """JSON 里以字符串形式出现的模板文件名（任意深度，去重后排序）。"""
    names: set[str] = set()

    def walk(obj: Any) -> None:
        if isinstance(obj, str):
            if obj.endswith(".png"):
                names.add(obj)
        elif isinstance(obj, dict):
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    try:
        walk(_load(path))
    except (OSError, json.JSONDecodeError):
        return []
    return sorted(names)


def template_sites(
    graph: dict,
    module_files: dict[str, str] | None = None,
) -> set[tuple[str, str, str]]:
    """扫出全图实际的（载体, 模板文件, 用途）——走整棵组合树，内联子项与 guard 同样算。

    `custom_recognitions` 已覆盖 v1/v2 两种形态与任意嵌套深度的内联子项；这里只按
    `MaaRM_Template` 过滤。settle 侧从 Custom 动作参数里取，`custom_action` 兼容
    v1 平铺（参数在节点顶层）与 v2 嵌套。模块侧判据集按 `module_files` 的登记读 JSON，
    载体名取登记里的值——不按文件路径猜。
    """
    module_files = MODULE_SIGNAL_FILES if module_files is None else module_files
    sites: set[tuple[str, str, str]] = set()
    for name, node in graph.items():
        if not isinstance(node, dict):
            continue
        for reco_name, param in custom_recognitions(node):
            if reco_name != "MaaRM_Template":
                continue
            for holder, use in ((param, "reco"), (param.get("guard"), "guard")):
                if not isinstance(holder, dict):
                    continue
                for t in holder.get("templates") or []:
                    if isinstance(t, str) and t:
                        sites.add((name, t, use))
        _act, a_param = custom_action(node)
        settle = a_param.get("settle")
        if isinstance(settle, dict):
            for t in settle.get("templates") or []:
                if isinstance(t, str) and t:
                    sites.add((name, t, "settle"))
    for rel, carrier in sorted(module_files.items()):
        for t in template_refs_in_json(PACK / rel):
            sites.add((carrier, t, "module"))
    return sites


def template_admission_checks(
    graph: dict,
    files: dict[str, str] | None = None,
    sites: dict[str, tuple[tuple[str, str], ...]] | None = None,
    debt: frozenset[str] | None = None,
    module_files: dict[str, str] | None = None,
) -> list[str]:
    """校验器第 13 条：模板件的文件类型、使用点与带字台账三向对齐。

    双向都查：图里有、表里没有 = 未登记（新增一张图/一处用法）；表里有、图里没有 =
    登记腐坏（该处已删，登记行必须一起删，否则登记表会慢慢变成一份与真实无干的清单）。
    表自身也查：kind / use 写错字会让闸门静默失效，所以取值必须先过枚举。
    """
    files = TEMPLATE_FILE_KINDS if files is None else files
    sites = TEMPLATE_SITES if sites is None else sites
    debt = TEXT_BTN_DEBT if debt is None else debt
    problems: list[str] = []

    for f, kind in sorted(files.items()):
        if kind not in TEMPLATE_KINDS:
            problems.append(f"登记表: 模板 {f} 的类型 {kind!r} 非法（可选 "
                            f"{'/'.join(sorted(TEMPLATE_KINDS))}）")
    declared: set[tuple[str, str, str]] = set()
    for node, pairs in sites.items():
        for f, use in pairs:
            if use not in TEMPLATE_USES:
                problems.append(f"登记表: {node} 的 {f} 用途 {use!r} 非法（可选 "
                                f"{'/'.join(sorted(TEMPLATE_USES))}）")
                continue
            declared.add((node, f, use))

    actual = template_sites(graph, module_files)
    for node, f, use in sorted(actual - declared):
        problems.append(
            f"{node}: 模板 {f} 以 {use} 用途出现但未登记 → 在 TEMPLATE_SITES 补一行并说明"
            f"为什么这里必须用图（带字控件请先说明为何不能用文字判据）")
    for node, f, use in sorted(declared - actual):
        problems.append(
            f"{node}: 登记了 {f} 作 {use}，图上已经没有这处用法 → 同步删掉登记行"
            f"（登记表与真实不符时，未登记检查会失效）")
    for f in sorted({f for _n, f, _u in actual} - set(files)):
        problems.append(
            f"模板 {f} 未登记类型 → 在 TEMPLATE_FILE_KINDS 写明它是无字图形、结构锚点还是"
            f"带字控件（带字控件会计入台账）")

    now_debt = {f"{n}|{f}" for n, f, use in actual
                if use in ("reco", "module") and files.get(f) == "text_btn"}
    for key in sorted(now_debt - debt):
        problems.append(
            f"{key.replace('|', ' → ')}: 新增带字模板 → 带字控件应优先走文字判据；确需用图请"
            f"先在计划里排批次并写明理由，再登记进 TEXT_BTN_DEBT")
    for key in sorted(debt - now_debt):
        problems.append(
            f"{key.replace('|', ' → ')}: 台账里的带字模板已不在图中 → 该处已迁移，删掉这一行"
            f"把棘轮收紧（台账只许删不许加）")
    return problems


def _resource_json_files() -> list[Path]:
    """资源目录下的全部 JSON（归档区除外——默认发现也不扫归档）。"""
    return [p for p in sorted(PACK.rglob("*.json"))
            if "resources" in p.parts and "_archive" not in p.parts]


def _display_path(p: Path) -> str:
    """仓库内路径写成相对形式（报告与基线都按这个口径读）；仓外路径（测试夹具）原样给。"""
    try:
        return p.relative_to(REPO).as_posix()
    except ValueError:
        return p.as_posix()


def template_ref_file_checks(
    refs: dict[Path, list[str]],
    declared: set[Path],
    kinds: dict[str, str] | None = None,
) -> list[str]:
    """每份提到模板图的 JSON 都必须已声明，且图名都必须已登记类型。

    闸门只能看见落在数据里的模板事实，看不见代码字面量——所以这条的作用是把「新开一个
    数据文件、绕开登记」变成红，而不是假装没这回事。缺失的登记位补在 MODULE_SIGNAL_FILES。
    """
    kinds = TEMPLATE_FILE_KINDS if kinds is None else kinds
    problems: list[str] = []
    for path, names in sorted(refs.items()):
        if not names:
            continue
        if path not in declared:
            problems.append(
                f"{_display_path(path)}: 提到了模板图但没有声明 → pipeline 真源"
                f"与 MODULE_SIGNAL_FILES 之外不得出现模板名（模板事实必须落进闸门看得见的"
                f"数据，代码里的字面量闸门扫不到）")
        for n in names:
            if n not in kinds:
                problems.append(
                    f"{_display_path(path)}: 模板 {n} 未登记类型 → 在 "
                    f"TEMPLATE_FILE_KINDS 写明它是无字图形、结构锚点还是带字控件")
    return problems


def template_data_file_checks() -> list[str]:
    """资源目录全量兜底：扫所有 JSON，任何模板名都不得逃出登记表。"""
    refs = {p: template_refs_in_json(p) for p in _resource_json_files()}
    declared = set(pipeline_files()) | {PACK / rel for rel in MODULE_SIGNAL_FILES}
    return template_ref_file_checks(refs, declared)


def template_roi_area_checks(graph: dict) -> list[str]:
    """校验器第 13 条附：模板搜索区面积上限。

    搜索区是「这张图可能出现在哪里」，不是「整页都算」。区域越大，同形元素混进来的
    概率越高，命中分也越容易被背景稀释——一个 60% 屏幕大的搜索窗等于放弃了区域约束。
    settle 的搜索区同理（它决定「按钮还在不在」的判据范围）。
    """
    problems: list[str] = []

    def check(where: str, spec: dict) -> None:
        rect = spec.get("rect")
        if not (isinstance(rect, list) and len(rect) == 4
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in rect)):
            return
        area = (float(rect[2]) - float(rect[0])) * (float(rect[3]) - float(rect[1]))
        if area > TEMPLATE_ROI_MAX_AREA + 1e-9:
            problems.append(
                f"{where}: 模板搜索区面积 {round(area, 3)} 超过上限 {TEMPLATE_ROI_MAX_AREA}"
                f"（rect={rect}）→ 收窄到这个按钮真正会出现的位置")

    for name, node in graph.items():
        if not isinstance(node, dict):
            continue
        for reco_name, param in custom_recognitions(node):
            if reco_name == "MaaRM_Template" and (param.get("templates") or []):
                check(name, param)
            guard = param.get("guard")
            if reco_name == "MaaRM_Template" and isinstance(guard, dict):
                check(f"{name}.guard", guard)
        _act, a_param = custom_action(node)
        settle = a_param.get("settle")
        if isinstance(settle, dict) and (settle.get("templates") or []):
            check(f"{name}.settle", settle)
    return problems


def main() -> int:
    graph, origin = load_graph()
    errors, warns = validate_graph(graph)
    errors += manifest_id_checks()                 # 插件身份：字面量 ID、唯一、合法
    errors += plugin_prefix_checks(graph, origin)  # 插件节点前缀 = manifest.ID
    errors += action_checks(graph)
    errors += namespace_checks(graph, origin)
    errors += rect_checks(graph)    # 图侧几何全量（含无 policy 的模块）
    errors += template_fit_checks(graph, origin)  # 搜索区必须容纳模板（含 settle）
    errors += and_or_shape_checks(graph)          # And/Or 子项形态与无效参数
    errors += param_key_checks(graph)             # 桥参数键白名单（拼错即静默失效）
    errors += advance_blocklist_checks(graph)     # 文字兜底黑名单只有一处真源
    errors += template_admission_checks(graph)    # 模板件准入登记（文件类型/站点/带字台账）
    errors += template_data_file_checks()         # 资源目录 JSON 里的模板名不得逃出登记
    errors += template_roi_area_checks(graph)     # 模板搜索区面积上限
    for w in warns:
        print(f"[warn] {w}")
    for e in errors:
        print(f"[error] {e}")
    if errors:
        return 1
    print(f"[truth] OK：图 {len(graph)} 节点自洽")
    return 0


if __name__ == "__main__":
    sys.exit(main())
