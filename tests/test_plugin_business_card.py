# -*- coding: utf-8 -*-
"""插件业务卡门禁：带 GUI 入口的活动模块必须开业务卡（L1）。

为什么有这条：前端日志面板的卡片只来自 ``group_start``，卡头取
``fields.module_name``、终态取插件提交的 ``end(outcome)``（渲染口径见
apps/MaaRacingMaster.Shell/frontend/README.md「运行日志卡片」）。模块只调
``logger.log`` 时，业务结果与降级只能散在「其他日志」里，插件承诺的
success / warning / incomplete / failure 无处呈现，玩家看到的队列结果又只有
ok / fail——这正是「没做满」看着像成功的来源。

判据取静态形态：模块入口文件里（或它继承的 `core.logger.LogGroupHost` 共用件里）必须
出现 ``<logger>.group(..., fields={"module_name": ...})`` 与一次 ``end(`` 调用；
静态够用且不依赖运行时桩，行为细节由各插件自己的用例锁。

2026-12-14 起，四个插件的这套薄方法收在 `core/logger.py::LogGroupHost` 一处，插件入口
文件里不再逐字出现 `group(...)`。为不让「继承」变成豁免口子，这里改成两条同时锁：
插件入口要么自己开卡、要么继承 `LogGroupHost`；而 `LogGroupHost` 本身必须真的开卡
（带 `module_name`）并收卡。任一处退化即红。
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLUGINS = REPO / "maaracing_master" / "plugins"


def _plugin_entries() -> list[tuple[str, Path]]:
    """(插件 ID, 模块入口文件) —— 按 manifest 的 MODULE_CLASS 定位，与 registry 同口径。"""
    out: list[tuple[str, Path]] = []
    for manifest in sorted(PLUGINS.glob("*/manifest.py")):
        pid = manifest.parent.name
        if pid.startswith("_"):          # _archive 是归档区，不是插件
            continue
        tree = ast.parse(manifest.read_text(encoding="utf-8"))
        module_class = next(
            (n.value.value for n in tree.body
             if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == "MODULE_CLASS" for t in n.targets)
             and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)),
            None,
        )
        assert module_class, f"{pid} 的 manifest 缺字面量 MODULE_CLASS"
        entry = manifest.parent / f"{module_class.split('.', 1)[0]}.py"
        assert entry.is_file(), f"{pid} 的入口文件不存在: {entry}"
        out.append((pid, entry))
    return out


def _opens_business_card(tree: ast.AST) -> bool:
    """找 ``X.group(..., fields={'module_name': ...})``：卡头必须能取到模块名。"""
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "group"):
            continue
        for kw in node.keywords:
            if kw.arg != "fields" or not isinstance(kw.value, ast.Dict):
                continue
            keys = [k.value for k in kw.value.keys if isinstance(k, ast.Constant)]
            if "module_name" in keys:
                return True
    return False


def _ends_group(tree: ast.AST) -> bool:
    """找一次 ``.end(...)``：开卡不收卡的模块会在退出时留「未完成」卡。"""
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "end"
        for node in ast.walk(tree)
    )


def _inherits_log_group_host(tree: ast.AST) -> list[str]:
    """列出继承 `LogGroupHost` 的类名：卡是由共用件开的，入口文件里看不到 group()。"""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for base in node.bases:
            name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
            if name == "LogGroupHost":
                found.append(node.name)
    return found


def _calls_host_helpers(tree: ast.AST) -> tuple[bool, bool]:
    """入口文件是否真的**调用**了共用件的开卡/收卡方法（`self._open_grp` / `self._end_grp`）。

    只判「继承」是豁免口子：新插件写一行 `class X(LogGroupHost)` 就自动过关，卡其实
    一次都没开。判据必须落到调用点上，而不是类声明上。
    """
    opened = ended = False
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        holder = node.func.value
        if not (isinstance(holder, ast.Name) and holder.id == "self"):
            continue
        if node.func.attr == "_open_grp":
            opened = True
        elif node.func.attr == "_end_grp":
            ended = True
    return opened, ended


def test_shared_host_really_opens_and_closes_the_card():
    """继承豁免的前提：共用件本身必须开卡（带 module_name）并收卡。"""
    path = REPO / "maaracing_master" / "core" / "logger.py"
    assert path.is_file(), f"共用件真源不存在: {path}"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    assert _opens_business_card(tree), "LogGroupHost 没开业务卡（group + fields=module_name）"
    assert any(
        isinstance(node, ast.ClassDef) and node.name == "LogGroupHost"
        for node in ast.walk(tree)
    ), "core/logger.py 里找不到 LogGroupHost"
    assert _ends_group(tree), "LogGroupHost 没有 end(outcome)，终态无处提交"


def test_active_modules_open_and_close_a_business_card():
    plugins = _plugin_entries()
    assert plugins, "插件发现失效（一条都没扫到）"
    missing = []
    for pid, entry in plugins:
        tree = ast.parse(entry.read_text(encoding="utf-8"))
        inherited = _inherits_log_group_host(tree)
        if not (_opens_business_card(tree) or inherited):
            missing.append(f"{pid}: 未开业务卡（既没自己 group(..., fields=module_name)，"
                           "也没继承 LogGroupHost）")
        elif not _ends_group(tree) and not inherited:
            missing.append(f"{pid}: 开了卡但没有 end(outcome)，终态无处提交")
        elif inherited and not _opens_business_card(tree):
            # 继承只是拿到了能力，不是开卡的证据：调用点必须真的在。
            opened, ended = _calls_host_helpers(tree)
            if not opened:
                missing.append(f"{pid}: 继承了 LogGroupHost 却一次没调 self._open_grp(...)，"
                               "运行期根本不会有业务卡")
            if not ended:
                missing.append(f"{pid}: 继承了 LogGroupHost 却一次没调 self._end_grp(...)，"
                               "卡会一直挂着「未完成」")
    assert not missing, "带 GUI 入口的插件必须一次运行一张业务卡：\n" + "\n".join(missing)
