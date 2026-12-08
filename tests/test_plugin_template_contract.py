# -*- coding: utf-8 -*-
"""插件模板契约锁：templates/plugin/module.py 必须与 ActivityModule 的 bool 契约一致。

模板是新插件的起点；start/cleanup 返回 None 会被编排层判成「非自然完成 / 收尾失败」，
示例插件一跑就被污染态拒绝。这里把契约钉在模板上。
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
import types
from pathlib import Path


def _template():
    """以包形态加载模板：module.py 的 ID 从同包 manifest.py 引入。"""
    root = Path(__file__).resolve().parents[1] / "templates" / "plugin"
    pkg_name = "_maarm_plugin_template"
    spec = importlib.util.spec_from_file_location(
        pkg_name, root / "__init__.py", submodule_search_locations=[str(root)])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[pkg_name] = pkg
    spec.loader.exec_module(pkg)
    return importlib.import_module(f"{pkg_name}.module")


def test_template_cleanup_returns_true():
    m = _template().SampleModule(None)
    assert m.cleanup() is True


def test_template_start_returns_false_on_connect_failure():
    ctx = types.SimpleNamespace(connect=lambda: False)
    m = _template().SampleModule(ctx)
    assert m.start() is False


def test_template_start_returns_true_on_stop():
    ctx = types.SimpleNamespace(
        connect=lambda: True,
        lifecycle=types.SimpleNamespace(running=False))
    m = _template().SampleModule(ctx)
    assert m.start() is True