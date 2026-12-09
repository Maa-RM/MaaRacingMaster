# -*- coding: utf-8 -*-
"""插件业务卡门禁：带 GUI 入口的活动模块必须开业务卡（L1）。

为什么有这条：前端日志面板的卡片只来自 ``group_start``，卡头取
``fields.module_name``、终态取插件提交的 ``end(outcome)``（渲染口径见
apps/MaaRacingMaster.Shell/frontend/README.md「运行日志卡片」）。模块只调
``logger.log`` 时，业务结果与降级只能散在「其他日志」里，插件承诺的
success / warning / incomplete / failure 无处呈现，玩家看到的队列结果又只有
ok / fail——这正是「没做满」看着像成功的来源。

判据取静态形态：模块入口文件里必须出现
``<logger>.group(..., fields={"module_name": ...})`` 与一次 ``end(`` 调用；
静态够用且不依赖运行时桩，行为细节由各插件自己的用例锁。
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


def test_active_modules_open_and_close_a_business_card():
    plugins = _plugin_entries()
    assert plugins, "插件发现失效（一条都没扫到）"
    missing = []
    for pid, entry in plugins:
        tree = ast.parse(entry.read_text(encoding="utf-8"))
        if not _opens_business_card(tree):
            missing.append(f"{pid}: 未开业务卡（logger.group + fields.module_name）")
        elif not _ends_group(tree):
            missing.append(f"{pid}: 开了卡但没有 end(outcome)，终态无处提交")
    assert not missing, "带 GUI 入口的插件必须一次运行一张业务卡：\n" + "\n".join(missing)
