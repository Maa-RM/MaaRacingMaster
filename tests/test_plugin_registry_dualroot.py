# -*- coding: utf-8 -*-
"""插件双根扫描：用户数据目录插件根与安装目录内置插件根并行加载。

- 用户插件根 = user_data_dir()/plugins（升级不触碰，用户复制的插件住这里）；
  内置根 = maaracing_master/plugins（随包发行，升级时整体替换）；
- 同 ID 冲突以内置为准（随包版本与产品契约绑定），用户根副本跳过并记 WARNING；
- 用户插件按独立目录整包装载（包内相对导入可用），无 __init__.py 也接受；
- 单插件加载失败不阻断其它插件（与内置根同一容错口径）。

不重载注册表模块（其它测试持有 MODULE_REGISTRY 同一对象）：直接清空再重扫，
teardown 恢复真实环境后重扫还原。
"""

from __future__ import annotations

import ast
import importlib
import re
import shutil
import sys
import textwrap
from pathlib import Path

import pytest

from maaracing_master.core import registry as reg

_MANIFEST_TEMPLATE = textwrap.dedent(
    """\
    # -*- coding: utf-8 -*-
    from maaracing_master.core.base import ActivityModule

    ID = "{mod_id}"
    MODULE_CLASS = "manifest.PluginClass"

    class PluginClass(ActivityModule):
        NAME = "{mod_id}"
        STAGE_ORDER = ()
        REQUIRES = frozenset()
        REQUIRES_GAMEPAD_EXCLUSIVE = False
    """
)


def _make_plugin(plugins_dir, mod_id: str, manifest_text: str | None = None):
    """在指定插件根下造一个最小可注册插件目录，返回目录路径。"""
    d = plugins_dir / mod_id
    d.mkdir(parents=True)
    text = manifest_text if manifest_text is not None else _MANIFEST_TEMPLATE.format(mod_id=mod_id)
    (d / "manifest.py").write_text(text, encoding="utf-8")
    return d


@pytest.fixture
def rescan(monkeypatch, tmp_path):
    """APPDATA 指向临时目录后清空重扫；teardown 恢复环境并重扫还原。

    返回 (registry_module, user_plugins_dir)，后者尚不存在（用例自行创建）。
    """
    monkeypatch.setenv("APPDATA", str(tmp_path))

    def _rescan():
        reg.MODULE_REGISTRY.clear()
        reg._PLUGIN_DIRS.clear()
        reg._PLUGIN_VALIDITY.clear()
        reg._discover_plugins()

    _rescan()
    yield reg, tmp_path / "MaaRacingMaster" / "plugins"
    monkeypatch.undo()
    _rescan()


def test_user_plugin_registered(rescan):
    reg, user_root = rescan
    _make_plugin(user_root, "userplug_a")
    reg._discover_plugins()

    assert "userplug_a" in reg.MODULE_REGISTRY
    assert reg.get_plugin_dir("userplug_a") == user_root / "userplug_a"
    # 内置插件不受影响
    assert "infinite_drive" in reg.MODULE_REGISTRY


def test_user_plugin_without_init_py(rescan):
    """用户插件目录没有 __init__.py 也能整包装载（用户手工拷贝的常态形态）。"""
    reg, user_root = rescan
    d = _make_plugin(user_root, "userplug_b")
    assert not (d / "__init__.py").exists()

    reg._discover_plugins()
    assert "userplug_b" in reg.MODULE_REGISTRY


def test_user_plugin_relative_import(rescan):
    """MODULE_CLASS 指向插件内子模块（相对导入形态）时也能定位。"""
    reg, user_root = rescan
    d = _make_plugin(
        user_root,
        "userplug_c",
        textwrap.dedent(
            """\
            # -*- coding: utf-8 -*-
            ID = "userplug_c"
            MODULE_CLASS = "module.PluginClass"
            """
        ),
    )
    (d / "module.py").write_text(
        textwrap.dedent(
            """\
            # -*- coding: utf-8 -*-
            from maaracing_master.core.base import ActivityModule

            class PluginClass(ActivityModule):
                NAME = "userplug_c"
                STAGE_ORDER = ()
                REQUIRES = frozenset()
                REQUIRES_GAMEPAD_EXCLUSIVE = False
            """
        ),
        encoding="utf-8",
    )

    reg._discover_plugins()
    assert "userplug_c" in reg.MODULE_REGISTRY


_ABS_PLUGIN_IMPORT = re.compile(r"^\s*(?:from|import)\s+maaracing_master\.plugins\.")


def _runtime_py_files(plugin_dir: Path):
    """插件运行时文件：跳过 tests/ 与 tools/（测试与开发工具不随插件运行）。"""
    for path in plugin_dir.rglob("*.py"):
        parents = set(path.relative_to(plugin_dir).parts[:-1])
        if parents & {"tests", "tools"}:
            continue
        yield path


def _escaped_relative_imports(plugin_dir: Path, path: Path) -> list[tuple[int, str]]:
    """越过本插件包的相对导入 (行号, 描述)。

    插件根下的模块 level=1 指向插件包本身；子包内 level 不超过包深度 + 1 仍在插件内。
    再往上一级就指向 `plugins` 包根或兄弟插件——内置根会串到别的插件，用户根会指向
    合成包根，两条都不是本插件目录。
    """
    depth = len(path.relative_to(plugin_dir).parts) - 1
    hits: list[tuple[int, str]] = []
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level > depth + 1:
            hits.append((node.lineno,
                         f"from {'.' * node.level}{node.module or ''} import ..."))
    return hits


def test_plugin_runtime_code_never_imports_plugins_by_absolute_path():
    """插件对自己的引用必须走相对导入。

    用户根的插件装进另一个合成包名，绝对包名 `maaracing_master.plugins.<id>`
    会把资源常量指回内置目录（内置副本不在时直接导入失败）；这条同时守住
    「插件之间不得互相 import」。
    """
    offenders: list[str] = []
    for plugin_dir in reg._plugin_entries(reg._PLUGINS_ROOT):
        for path in _runtime_py_files(plugin_dir):
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _ABS_PLUGIN_IMPORT.match(line):
                    rel = path.relative_to(reg._PLUGINS_ROOT)
                    offenders.append(f"{rel}:{lineno}: {line.strip()}")
    assert not offenders, (
        "插件运行时文件出现绝对插件包导入（外置到用户根会指错目录或导入失败）：\n"
        + "\n".join(offenders))


def test_plugin_runtime_code_never_imports_across_plugin_packages():
    """插件的相对导入不得越过自己的包：跨插件复用只能落到 core 公共层。"""
    offenders: list[str] = []
    for plugin_dir in reg._plugin_entries(reg._PLUGINS_ROOT):
        for path in _runtime_py_files(plugin_dir):
            for lineno, desc in _escaped_relative_imports(plugin_dir, path):
                rel = path.relative_to(reg._PLUGINS_ROOT)
                offenders.append(f"{rel}:{lineno}: {desc}")
    assert not offenders, (
        "插件运行时文件出现越过本插件包的相对导入（内置根会串到兄弟插件，"
        "用户根会指向合成包根；跨插件复用请走 core 公共层）：\n"
        + "\n".join(offenders))


def test_relative_import_gate_flags_escape_and_keeps_internal(tmp_path):
    """回归锁：包内相对导入放行，越过插件根的按下标报出。"""
    plugin_dir = tmp_path / "plug"
    (plugin_dir / "sub").mkdir(parents=True)
    top = plugin_dir / "module.py"
    top.write_text(
        "from .manifest import ID\n"
        "from . import helper\n"
        "from ..motorcade import shop\n",
        encoding="utf-8",
    )
    deep = plugin_dir / "sub" / "deep.py"
    deep.write_text(
        "from .. import sibling\n"
        "from ...other import x\n",
        encoding="utf-8",
    )

    assert _escaped_relative_imports(plugin_dir, top) == [
        (3, "from ..motorcade import ..."),
    ]
    assert _escaped_relative_imports(plugin_dir, deep) == [
        (2, "from ...other import ..."),
    ]


def test_external_copy_reads_resources_inside_the_copy(tmp_path):
    """整目录复制到用户根后，模块代码与它读的资源都必须落在副本里。

    这是「拷走即卸载、放入即安装」的底线：外置插件的包名会变，资源常量若写死
    内置包名，运行时读的仍是内置那份（内置删掉则模块直接导入失败、被跳过）。
    """
    src = reg._PLUGINS_ROOT / "motorcade"
    dst = tmp_path / "motorcade"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    pkg = reg._ensure_user_plugin_pkg(dst)
    try:
        module = importlib.import_module(f"{pkg}.module")
        assert Path(module.__file__).resolve().is_relative_to(dst.resolve()), "模块代码不来自副本"
        assert module.RES_DIR.resolve().is_relative_to(dst.resolve()), "资源仍指向内置目录"
        assert (module.RES_DIR / "pipeline" / "motorcade.json").is_file()
    finally:
        for name in [n for n in sys.modules if n == pkg or n.startswith(pkg + ".")]:
            sys.modules.pop(name, None)


def test_builtin_wins_same_id(rescan):
    """用户根出现与内置同 ID 的插件：内置版本为准，用户副本不注册。"""
    reg, user_root = rescan
    _make_plugin(user_root, "infinite_drive")  # 与内置插件同 ID
    reg._discover_plugins()

    assert "infinite_drive" in reg.MODULE_REGISTRY
    # 注册的物理目录必须仍是内置根
    builtin_root = reg._PLUGINS_ROOT
    assert reg.get_plugin_dir("infinite_drive").is_relative_to(builtin_root)


def test_user_plugin_with_builtin_step_id_is_rejected(rescan, monkeypatch):
    """与内置步骤同 ID 的插件不得注册：列表、配置与执行共用同一 id 空间。"""
    reg, user_root = rescan
    from maaracing_master.core.builtin_steps import BUILTIN_STEPS

    step_id = next(iter(BUILTIN_STEPS))
    logged: list[str] = []
    monkeypatch.setattr(reg.logger, "log",
                        lambda msg, level="INFO", **kwargs: logged.append(msg))
    _make_plugin(user_root, "userplug_step",
                 manifest_text=_MANIFEST_TEMPLATE.format(mod_id=step_id))
    reg._discover_plugins()

    assert step_id not in reg.MODULE_REGISTRY
    assert any("内置步骤" in msg for msg in logged)


def test_two_user_plugins_with_same_id_report_registered_source(rescan, monkeypatch):
    """两份用户插件同 ID：诊断点名先注册的那一份，而不是笼统说「内置」."""
    reg, user_root = rescan
    for dirname in ("aaa_first", "bbb_second"):
        d = user_root / dirname
        d.mkdir(parents=True)
        (d / "manifest.py").write_text(
            _MANIFEST_TEMPLATE.format(mod_id="dup_plug"), encoding="utf-8")
    logged: list[str] = []
    monkeypatch.setattr(reg.logger, "log",
                        lambda msg, level="INFO", **kwargs: logged.append(msg))
    reg._discover_plugins()

    assert "dup_plug" in reg.MODULE_REGISTRY
    assert reg.get_plugin_dir("dup_plug").name == "aaa_first"
    assert any("aaa_first" in msg for msg in logged), logged


def test_class_id_mismatch_registers_with_diagnosis(rescan, monkeypatch):
    """历史类 ID 与 manifest.ID 不一致：仍按 manifest 注册，并留下诊断。"""
    reg, user_root = rescan
    logged: list[str] = []
    monkeypatch.setattr(reg.logger, "log",
                        lambda msg, level="INFO", **kwargs: logged.append(msg))
    _make_plugin(
        user_root,
        "userplug_mismatch",
        manifest_text=textwrap.dedent(
            """\
            # -*- coding: utf-8 -*-
            from maaracing_master.core.base import ActivityModule

            ID = "userplug_mismatch"
            MODULE_CLASS = "manifest.PluginClass"

            class PluginClass(ActivityModule):
                ID = "other_id"
                NAME = "userplug_mismatch"
                STAGE_ORDER = ()
                REQUIRES = frozenset()
                REQUIRES_GAMEPAD_EXCLUSIVE = False
            """
        ),
    )
    reg._discover_plugins()

    assert "userplug_mismatch" in reg.MODULE_REGISTRY
    assert any("不一致" in msg for msg in logged), logged


def test_user_plugin_load_failure_isolated(rescan):
    """用户插件清单损坏只跳过自身，其余插件照常注册。"""
    reg, user_root = rescan
    _make_plugin(user_root, "userplug_broken", manifest_text="ID = 'userplug_broken'\nraise RuntimeError('坏插件')\n")
    _make_plugin(user_root, "userplug_ok")
    reg._discover_plugins()

    assert "userplug_broken" not in reg.MODULE_REGISTRY
    assert "userplug_ok" in reg.MODULE_REGISTRY


def test_user_plugin_broken_init_isolated_and_cache_cleaned(rescan):
    """包初始化失败（__init__.py 抛异常/语法错误）与注册同一容错边界：
    只跳过自身，不阻断扫描（更不阻断后端启动）；失败的导入缓存必须清理，
    修复后的插件下次扫描可重新装载。"""
    reg, user_root = rescan
    d = _make_plugin(user_root, "userplug_badinit")
    (d / "__init__.py").write_text("raise RuntimeError('包初始化即炸')\n", encoding="utf-8")
    _make_plugin(user_root, "userplug_ok")

    reg._discover_plugins()  # 不得抛异常冒泡出扫描

    assert "userplug_badinit" not in reg.MODULE_REGISTRY
    assert "userplug_ok" in reg.MODULE_REGISTRY
    broken_pkg = f"{reg._USER_PLUGIN_PACKAGE}.userplug_badinit"
    assert broken_pkg not in sys.modules, "失败插件的半成品模块不得残留导入缓存"

    # 用户修复插件后（去掉坏 __init__）：下次扫描可正常装载
    (d / "__init__.py").unlink()
    reg._discover_plugins()
    assert "userplug_badinit" in reg.MODULE_REGISTRY


def test_user_plugin_failed_init_clears_submodule_cache(rescan):
    """包初始化先导入辅助模块再失败：失败插件本次导入的全部子模块都不得残留导入缓存
    （只清父包不够——同进程修复重扫会读到旧辅助模块），修复后重扫装载新内容。"""
    reg, user_root = rescan
    d = _make_plugin(user_root, "userplug_submod")
    (d / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (d / "__init__.py").write_text(
        "from . import helper\nraise RuntimeError('导入辅助模块后炸')\n", encoding="utf-8")

    reg._discover_plugins()  # 不抛异常冒泡
    assert "userplug_submod" not in reg.MODULE_REGISTRY

    pkg_prefix = f"{reg._USER_PLUGIN_PACKAGE}.userplug_submod"
    leaked = [k for k in sys.modules if k == pkg_prefix or k.startswith(pkg_prefix + ".")]
    assert leaked == [], f"失败插件的模块残留导入缓存: {leaked}"

    # 用户修复插件（辅助模块内容变更）：同一进程重扫装载新内容，不读到旧缓存
    (d / "__init__.py").write_text("from . import helper\n", encoding="utf-8")
    (d / "helper.py").write_text("VALUE = 2\n", encoding="utf-8")
    reg._discover_plugins()
    assert "userplug_submod" in reg.MODULE_REGISTRY
    helper = sys.modules[f"{reg._USER_PLUGIN_PACKAGE}.userplug_submod.helper"]
    assert helper.VALUE == 2, "重扫不得复用失败轮残留的旧辅助模块"


def test_user_root_missing_is_fine(rescan):
    """用户数据目录还没有插件根（首次启动常态）：扫描不报错，内置照常。"""
    reg, user_root = rescan
    assert not user_root.exists()

    reg._discover_plugins()
    assert "infinite_drive" in reg.MODULE_REGISTRY


def test_user_plugin_assets_checked_at_user_root(rescan):
    """REQUIRED_ASSETS 资源存在性校验定位到用户插件目录（双根之一）。"""
    reg, user_root = rescan
    _make_plugin(
        user_root,
        "userplug_assets",
        textwrap.dedent(
            """\
            # -*- coding: utf-8 -*-
            from maaracing_master.core.base import ActivityModule

            ID = "userplug_assets"
            MODULE_CLASS = "manifest.PluginClass"

            class PluginClass(ActivityModule):
                NAME = "userplug_assets"
                STAGE_ORDER = ()
                REQUIRES = frozenset()
                REQUIRES_GAMEPAD_EXCLUSIVE = False
                REQUIRED_ASSETS = ("resources/model.bin",)
            """
        ),
    )
    reg._discover_plugins()

    missing = reg.check_required_assets("userplug_assets")
    assert len(missing) == 1
    # 缺失项按声明的物理位置报：用户插件目录内
    assert str(user_root / "userplug_assets" / "resources" / "model.bin") in missing[0]


def test_required_assets_cannot_escape_plugin_root(rescan):
    """声明路径越出插件根：即使目标文件存在也按缺失处理（整目录移植的边界）。"""
    reg, user_root = rescan
    _make_plugin(
        user_root,
        "userplug_escape",
        textwrap.dedent(
            """\
            # -*- coding: utf-8 -*-
            from maaracing_master.core.base import ActivityModule

            ID = "userplug_escape"
            MODULE_CLASS = "manifest.PluginClass"

            class PluginClass(ActivityModule):
                NAME = "userplug_escape"
                STAGE_ORDER = ()
                REQUIRES = frozenset()
                REQUIRES_GAMEPAD_EXCLUSIVE = False
                REQUIRED_ASSETS = ("../outside.bin",)
            """
        ),
    )
    (user_root / "outside.bin").write_text("x", encoding="utf-8")
    reg._discover_plugins()

    assert reg.check_required_assets("userplug_escape")


def test_required_assets_reject_absolute_path_inside_root(rescan):
    """绝对路径即使当前落在插件根内也按缺失处理：搬目录后必然失效。"""
    reg, user_root = rescan
    plug = user_root / "userplug_abs"
    target = plug / "resources" / "model.bin"
    target.parent.mkdir(parents=True)
    target.write_text("x", encoding="utf-8")
    (plug / "manifest.py").write_text(
        textwrap.dedent(
            f"""\
            # -*- coding: utf-8 -*-
            from maaracing_master.core.base import ActivityModule

            ID = "userplug_abs"
            MODULE_CLASS = "manifest.PluginClass"

            class PluginClass(ActivityModule):
                NAME = "userplug_abs"
                STAGE_ORDER = ()
                REQUIRES = frozenset()
                REQUIRES_GAMEPAD_EXCLUSIVE = False
                REQUIRED_ASSETS = ({str(target)!r},)
            """
        ),
        encoding="utf-8",
    )
    reg._discover_plugins()

    assert reg.check_required_assets("userplug_abs")


def test_template_plugin_loads_from_user_root(rescan):
    """模板整目录放进用户根即可注册：身份取 manifest.ID，资源指向副本。"""
    reg, user_root = rescan
    src = reg._PLUGINS_ROOT.parent.parent / "templates" / "plugin"
    dst = user_root / "sample"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    reg._discover_plugins()

    assert "sample" in reg.MODULE_REGISTRY
    assert reg.get_plugin_dir("sample") == dst
    cls = reg.MODULE_REGISTRY["sample"]
    assert cls.ID == "sample"
    assert Path(cls.__module__.replace(".", "/")).name == "module"


_CONFIG_NO_SETTER = textwrap.dedent(
    """\
    # -*- coding: utf-8 -*-
    from maaracing_master.core.base import ActivityModule

    ID = "{mod_id}"
    MODULE_CLASS = "manifest.PluginClass"

    class PluginClass(ActivityModule):
        NAME = "{mod_id}"
        STAGE_ORDER = ()
        DEFAULT_MODULE_CONFIG = {{"loop": 3}}
    """
)

_CONFIG_WITH_SETTER = _CONFIG_NO_SETTER + (
    "    def set_module_config(self, config):\n"
    "        self.config = dict(config)\n"
)


def test_plugin_declaring_config_without_setter_rejected(rescan):
    """声明了配置面却没有注入入口：注册期拒绝，不留给运行期一条 WARNING。

    面板能改值、值永远进不去，玩家侧只表现为「设了没用」；注册期拒绝让它在
    接入测试里直接红。
    """
    reg, user_root = rescan
    _make_plugin(user_root, "userplug_noset", _CONFIG_NO_SETTER.format(mod_id="userplug_noset"))

    reg._discover_plugins()
    assert "userplug_noset" not in reg.MODULE_REGISTRY


def test_plugin_declaring_config_with_setter_registered(rescan):
    """实现了注入入口的配置面插件照常注册——拒绝只针对缺入口的那种。"""
    reg, user_root = rescan
    _make_plugin(user_root, "userplug_withset", _CONFIG_WITH_SETTER.format(mod_id="userplug_withset"))

    reg._discover_plugins()
    assert "userplug_withset" in reg.MODULE_REGISTRY
    cls = reg.MODULE_REGISTRY["userplug_withset"]
    assert callable(cls.set_module_config)
