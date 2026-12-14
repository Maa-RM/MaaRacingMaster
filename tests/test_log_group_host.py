# -*- coding: utf-8 -*-
"""日志组归属薄方法的共用件契约（`core.logger.LogGroupHost`）。

为什么单独锁这份：这套「开卡 / 写卡 / 收卡 + 图组号同步」的薄方法原来在四个插件里
各抄一份、函数体逐字相同。抽共用件最容易踩的坑有两个，而且都不会让现有测试变红：

1. **日志出口走错对象**——共用件若直接用 core 的日志单例，插件测试的
   `monkeypatch.setattr(<插件模块>, "logger", 桩)` 就收不到日志，大量「正文是否都
   归卡」的断言会静默失效。这里用桩证明 `_tlog` 走的是**本模块别名**。
2. **抽了一半**——某个插件留着自己的副本，等于共用件没生效，下次改动仍然要改四处。
   这里逐个插件断言方法不再留在类的 `__dict__` 里（infinite_drive 的轮次组
   `_open_grp` 是有意覆盖，单独放行）。
"""
from __future__ import annotations

import importlib

import pytest

from maaracing_master.core.logger import LogGroupHost

# (插件模块名, 模块类名)：模块级导入会拉起 cv2 等重依赖，故用 importlib 按需取。
MODULES = [
    ("maaracing_master.plugins.daily_claim.module", "DailyClaimModule"),
    ("maaracing_master.plugins.manager_daily.module", "ManagerDailyModule"),
    ("maaracing_master.plugins.motorcade.module", "MotorcadeModule"),
    ("maaracing_master.plugins.infinite_drive.module", "InfiniteDriveModule"),
]

SHARED_METHODS = ("_tlog", "_end_grp", "_sync_log_group")


def _mod(name: str):
    return importlib.import_module(name)


class _Handle:
    def __init__(self, rec, gid):
        self._rec = rec
        self.id = gid

    def log(self, msg, level="INFO", fields=None) -> None:
        self._rec.body.append((self.id, level, msg, dict(fields or {})))

    def end(self, outcome=None) -> None:
        self._rec.ends.append((self.id, outcome))


class _Logger:
    """桩：照插件测试的形态，`group()` 开卡、`log()` 收裸行。"""

    def __init__(self) -> None:
        self.starts = []
        self.body = []
        self.ends = []
        self.lines = []
        self._n = 0

    def log(self, msg, level="INFO", channel=None, **kw) -> None:
        self.lines.append((level, msg))

    def group(self, title, kind=None, channel=None, fields=None):
        self._n += 1
        gid = f"g-{self._n}"
        self.starts.append((gid, title, kind, dict(fields or {})))
        return _Handle(self, gid)


class _NoGroupLogger:
    """只有 log() 的桩：模拟「测试桩 / 前提判定」场景（无 group()）。"""

    def __init__(self) -> None:
        self.lines = []

    def log(self, msg, level="INFO", channel=None, **kw) -> None:
        self.lines.append((level, msg))


class _Graph:
    def __init__(self) -> None:
        self.log_group = None
        self.syncs = []

    def set_log_group(self, gid) -> None:
        self.log_group = gid
        self.syncs.append(gid)


def _bare(cls):
    """不经 __init__ 造实例（四个模块的 __init__ 都要 ctx / 重依赖）。"""
    return cls.__new__(cls)


def test_all_four_plugins_inherit_the_shared_host():
    for mod_name, cls_name in MODULES:
        cls = getattr(_mod(mod_name), cls_name)
        assert issubclass(cls, LogGroupHost), f"{cls_name} 没继承 LogGroupHost"


def test_no_plugin_keeps_a_private_copy():
    for mod_name, cls_name in MODULES:
        cls = getattr(_mod(mod_name), cls_name)
        for name in SHARED_METHODS:
            assert name not in cls.__dict__, f"{cls_name} 还留着自己的 {name}，共用件没生效"


def test_infinite_drive_only_overrides_the_round_group():
    """infinite_drive 的轮次组要带 round_no / parent_group_id，属有意覆盖。"""
    cls = _mod("maaracing_master.plugins.infinite_drive.module").InfiniteDriveModule
    assert "_open_grp" in cls.__dict__
    assert "round_no" in cls.__dict__["_open_grp"].__code__.co_varnames


def test_tlog_goes_through_the_module_alias(monkeypatch):
    """关键约束：出口是本模块的 `logger` 别名，不是 core 的日志单例。"""
    mod = _mod("maaracing_master.plugins.daily_claim.module")
    stub = _Logger()
    monkeypatch.setattr(mod, "logger", stub)
    inst = _bare(mod.DailyClaimModule)
    inst._log_grp = None
    inst._tlog("无组时落裸行", layer="report")
    assert stub.lines == [("INFO", "无组时落裸行")], "无组时必须落本模块的裸行日志"


def test_open_group_uses_module_alias_and_syncs_graph(monkeypatch):
    mod = _mod("maaracing_master.plugins.daily_claim.module")
    stub = _Logger()
    monkeypatch.setattr(mod, "logger", stub)
    inst = _bare(mod.DailyClaimModule)
    inst.NAME = "每日奖励领取"
    inst._log_grp = None
    inst._graph = _Graph()

    inst._open_grp("[每日奖励领取]")
    gid, title, kind, fields = stub.starts[0]
    assert (title, kind, fields["module_name"]) == ("[每日奖励领取]", "session", "每日奖励领取")
    assert inst._graph.syncs == [gid], "开组后组号必须同步给导航图"

    inst._tlog("归卡正文", "WARNING", layer="detail")
    assert stub.body == [(gid, "WARNING", "归卡正文", {"layer": "detail"})]
    assert stub.lines == [], "开组后不得再落裸行"

    inst._end_grp("warning")
    assert stub.ends == [(gid, "warning")]
    assert inst._graph.syncs[-1] is None, "收卡后要把组号从图上摘掉"
    inst._end_grp("failure")
    assert stub.ends == [(gid, "warning")], "重复收卡必须幂等，不得再产生 group_end"


def test_open_group_twice_closes_the_first(monkeypatch):
    """上一组没收就开新组：必须先收掉旧的，否则业务卡会挂两张。"""
    mod = _mod("maaracing_master.plugins.daily_claim.module")
    stub = _Logger()
    monkeypatch.setattr(mod, "logger", stub)
    inst = _bare(mod.DailyClaimModule)
    inst.NAME = "每日奖励领取"
    inst._log_grp = None
    inst._graph = _Graph()

    inst._open_grp("[每日奖励领取]")
    inst._open_grp("[每日奖励领取]")
    assert [end[0] for end in stub.ends] == ["g-1"]
    assert inst._log_grp.id == "g-2"


def test_stub_without_group_falls_back_to_one_line(monkeypatch):
    """测试桩/前提判定场景：没有 group() 时保留 legacy 单行行为，不能炸。"""
    mod = _mod("maaracing_master.plugins.daily_claim.module")
    stub = _NoGroupLogger()
    monkeypatch.setattr(mod, "logger", stub)
    inst = _bare(mod.DailyClaimModule)
    inst.NAME = "每日奖励领取"
    inst._log_grp = None
    inst._graph = _Graph()

    inst._open_grp("[每日奖励领取]")
    assert stub.lines == [("INFO", "[每日奖励领取]")]
    assert inst._log_grp is None, "没有 group() 就不该留下句柄"
    inst._tlog("仍落裸行")
    assert stub.lines[-1] == ("INFO", "仍落裸行")


def test_motorcade_can_pass_its_own_kind(monkeypatch):
    """motorcade 调 `_open_grp(title, "session")`：kind 必须能透传。"""
    mod = _mod("maaracing_master.plugins.motorcade.module")
    stub = _Logger()
    monkeypatch.setattr(mod, "logger", stub)
    inst = _bare(mod.MotorcadeModule)
    inst.NAME = "车队经营"
    inst._log_grp = None
    inst._graph = _Graph()
    inst._open_grp("[车队经营]", "session")
    assert stub.starts[0][2] == "session"
    assert stub.starts[0][3] == {"module_name": "车队经营"}


@pytest.mark.parametrize("mod_name,cls_name", MODULES)
def test_instances_start_without_a_group(mod_name, cls_name):
    """四个模块的 __init__ 都显式置 `_log_grp = None`：首轮前的日志不得混进上一张卡。"""
    cls = getattr(_mod(mod_name), cls_name)
    inst = cls(None)
    assert inst._log_grp is None
