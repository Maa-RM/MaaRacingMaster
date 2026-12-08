# -*- coding: utf-8 -*-
"""模块配置的分槽存储、键白名单与「读配置不建实例」契约。

三条要守住的：
1. **按模块分槽**：切换模块不丢彼此的配置，也不再互相覆盖；
2. **键白名单跟着模块走**（`DEFAULT_MODULE_CONFIG`）：core 不再硬编码任何模块的字段名；
3. **读配置不创建实例**：模块代码不得因为"被看一眼配置"而执行。

本文件导入 core.sidecar（经 controller 拉 maa 等重依赖），缺依赖时整文件 SKIP。
主体用假注册表（不依赖真实插件能否加载），末尾一条针对真实模块的回归锁。
"""
from __future__ import annotations

import threading

import pytest

try:
    from maaracing_master.core import sidecar as sc
    from maaracing_master.core.sidecar import SidecarService
    _OK, _ERR = True, ""
except Exception as exc:  # noqa: BLE001
    _OK, _ERR = False, str(exc)

pytestmark = pytest.mark.skipif(
    not _OK, reason=f"模块配置测试需要完整运行时依赖：{_ERR}"
)


# ---------- 假注册表（实例化即报错，用来证明"读配置没建实例"）----------

class _NoInstantiateModule:
    """配置面可静态读取，但**构造即失败**——只要测试通过，就说明没人构造它。"""

    DEFAULT_MODULE_CONFIG: dict = {}


class _FakeA(_NoInstantiateModule):
    ID = "fake_a"
    DEFAULT_MODULE_CONFIG = {"alpha": 1, "beta": "x"}

    def __init__(self, ctx=None):  # pragma: no cover —— 被调用即测试失败
        raise AssertionError("读配置不得构造模块实例")


class _FakeB(_NoInstantiateModule):
    ID = "fake_b"
    DEFAULT_MODULE_CONFIG = {"gamma": False}

    def __init__(self, ctx=None):  # pragma: no cover
        raise AssertionError("读配置不得构造模块实例")


_FAKE_REG = {"fake_a": _FakeA, "fake_b": _FakeB}


@pytest.fixture
def fake_registry(monkeypatch):
    monkeypatch.setattr(sc, "MODULE_REGISTRY", _FAKE_REG)
    monkeypatch.setattr(sc, "module_expired", lambda mid: False)
    return _FAKE_REG


# ---------- 裸服务：只装配置路径用到的那几个字段 ----------

class _StubController:
    def __init__(self):
        self.active_module = None
        self.current_module_id = ""

    def active_module_snapshot(self):
        return (self.current_module_id, self.active_module)


class _StubLiveModule:
    """运行中的模块实例（只实现读配置接口）。"""

    ID = "fake_a"

    def get_module_config(self):
        return {"alpha": 9, "_state": {"running": True}}


def _svc(monkeypatch, selected="fake_a", cache=None, live=None):
    svc = object.__new__(SidecarService)
    svc._lock = threading.RLock()
    svc._controller = _StubController()
    svc._controller.active_module = live
    svc._controller.current_module_id = getattr(live, "ID", "") if live is not None else ""
    svc._selected_module = selected
    svc._module_config_cache = dict(cache or {})
    svc._module_config_rev = {}
    svc._config_meta_notes = {}
    svc.saved_profiles = []
    monkeypatch.setattr(sc, "_save_profile", lambda partial: svc.saved_profiles.append(partial))
    return svc


# ---------- profile 段解析（新旧两种格式）----------

def test_parse_slots_new_format():
    slots = sc._parse_module_config_slots({"fake_a": {"alpha": 2}, "fake_b": {"gamma": True}})
    assert slots == {"fake_a": {"alpha": 2}, "fake_b": {"gamma": True}}


def test_parse_slots_legacy_flat_format_migrates():
    """旧单槽格式（flat dict + module_id）→ 归到该 module_id 的槽，值不丢。"""
    slots = sc._parse_module_config_slots(
        {"module_id": "fake_a", "alpha": 7, "beta": "y"}
    )
    assert slots == {"fake_a": {"alpha": 7, "beta": "y"}}


def test_parse_slots_drops_non_dict_slot_values():
    slots = sc._parse_module_config_slots({"fake_a": {"alpha": 1}, "fake_b": "garbage"})
    assert slots == {"fake_a": {"alpha": 1}}


@pytest.mark.parametrize("bad", [None, [], "x", 3])
def test_parse_slots_non_dict_input(bad):
    assert sc._parse_module_config_slots(bad) == {}


# ---------- 默认值静态可读（不构造实例）----------

def test_defaults_are_read_statically(fake_registry):
    """默认值来自模块类声明，读取过程不构造实例（假类的 __init__ 会抛）。"""
    assert sc._module_config_defaults("fake_a") == {"alpha": 1, "beta": "x"}
    assert sc._module_config_defaults("fake_b") == {"gamma": False}


def test_defaults_unknown_module_is_empty(fake_registry):
    assert sc._module_config_defaults("no_such_module") == {}


# ---------- 回填：分槽、迁移、过滤 ----------

def test_restore_multislot(monkeypatch, fake_registry):
    svc = _svc(monkeypatch)
    monkeypatch.setattr(
        sc, "_load_profile",
        lambda: {"module_config": {"fake_a": {"alpha": 5}, "fake_b": {"gamma": True}}},
    )
    svc._restore_profile()
    assert svc._module_config_cache == {"fake_a": {"alpha": 5}, "fake_b": {"gamma": True}}


def test_restore_legacy_single_slot(monkeypatch, fake_registry):
    """旧格式迁移后值仍在（升级不丢用户已设的配置）。"""
    svc = _svc(monkeypatch)
    monkeypatch.setattr(
        sc, "_load_profile",
        lambda: {"module_config": {"module_id": "fake_b", "gamma": True}},
    )
    svc._restore_profile()
    assert svc._module_config_cache == {"fake_b": {"gamma": True}}


def test_restore_drops_undeclared_keys(monkeypatch, fake_registry):
    """模块没声明过的键（手工塞进 profile 的垃圾）一律丢弃。"""
    svc = _svc(monkeypatch)
    monkeypatch.setattr(
        sc, "_load_profile",
        lambda: {"module_config": {"fake_a": {"alpha": 1, "injected": "x"}}},
    )
    svc._restore_profile()
    assert svc._module_config_cache == {"fake_a": {"alpha": 1}}


def test_restore_drops_unregistered_module(monkeypatch, fake_registry):
    svc = _svc(monkeypatch)
    monkeypatch.setattr(
        sc, "_load_profile",
        lambda: {"module_config": {"ghost": {"whatever": 1}, "fake_a": {"alpha": 1}}},
    )
    svc._restore_profile()
    assert svc._module_config_cache == {"fake_a": {"alpha": 1}}


def test_restore_drops_expired_module(monkeypatch, fake_registry):
    svc = _svc(monkeypatch)
    monkeypatch.setattr(sc, "module_expired", lambda mid: mid == "fake_b")
    monkeypatch.setattr(
        sc, "_load_profile",
        lambda: {"module_config": {"fake_a": {"alpha": 1}, "fake_b": {"gamma": True}}},
    )
    svc._restore_profile()
    assert svc._module_config_cache == {"fake_a": {"alpha": 1}}


# ---------- 读写：分槽隔离 / 未知键 / 不建实例 ----------

def test_get_returns_declared_defaults_when_no_cache(monkeypatch, fake_registry):
    svc = _svc(monkeypatch)
    ok, cfg, err = svc.get_module_config({"module_id": "fake_a"})
    assert ok and err is None
    assert cfg["alpha"] == 1 and cfg["beta"] == "x"


def test_set_then_get_is_isolated_per_module(monkeypatch, fake_registry):
    """多槽隔离：给 B 写配置不影响 A 的槽，反之亦然。"""
    svc = _svc(monkeypatch)
    svc.set_module_config({"module_id": "fake_a", "config": {"alpha": 42}})
    svc.set_module_config({"module_id": "fake_b", "config": {"gamma": True}})

    _, a, _ = svc.get_module_config({"module_id": "fake_a"})
    _, b, _ = svc.get_module_config({"module_id": "fake_b"})
    assert a["alpha"] == 42 and b["gamma"] is True
    # 两槽互不污染：A 的 alpha 不该出现在 B 的配置里
    assert "alpha" not in b and "gamma" not in a


def test_set_ignores_undeclared_keys(monkeypatch, fake_registry):
    svc = _svc(monkeypatch)
    _, cfg, _ = svc.set_module_config(
        {"module_id": "fake_a", "config": {"alpha": 2, "injected": "x"}}
    )
    assert cfg["alpha"] == 2 and "injected" not in cfg
    assert svc._module_config_cache["fake_a"] == {"alpha": 2}


def test_set_persists_multislot_snapshot_without_module_id(monkeypatch, fake_registry):
    """落盘快照是新格式（模块 id → 配置），槽内不混入 module_id 字段。"""
    svc = _svc(monkeypatch)
    svc.set_module_config({"module_id": "fake_a", "config": {"alpha": 1}})
    svc.set_module_config({"module_id": "fake_b", "config": {"gamma": False}})
    last = svc.saved_profiles[-1]
    assert set(last["module_config"].keys()) == {"fake_a", "fake_b"}
    assert "module_id" not in last["module_config"]["fake_a"]
    assert "module_id" not in last["module_config"]["fake_b"]


def test_read_and_write_never_construct_module(monkeypatch, fake_registry):
    """读写路径都不构造实例：假注册表里的类一构造就抛 AssertionError。"""
    svc = _svc(monkeypatch)
    assert svc.get_module_config({"module_id": "fake_a"})[0]
    assert svc.set_module_config({"module_id": "fake_a", "config": {"alpha": 3}})[0]
    assert svc.get_module_config({"module_id": "fake_b"})[0]


def test_set_without_module_id_is_rejected(monkeypatch, fake_registry):
    """任务列表化后没有「当前选中模块」可兜底：读/写谁的配置必须点名。"""
    svc = _svc(monkeypatch, selected=None)
    ok, _, err = svc.set_module_config({"config": {"alpha": 1}})
    assert not ok and "缺少 module_id" in err
    ok2, _, err2 = svc.get_module_config({})
    assert not ok2 and "缺少 module_id" in err2


def test_set_unknown_module_is_rejected(monkeypatch, fake_registry):
    svc = _svc(monkeypatch)
    ok, _, err = svc.set_module_config({"module_id": "ghost", "config": {"alpha": 1}})
    assert not ok and "模块不存在" in err


# ---------- 运行中：实例权威 ----------

def test_live_instance_is_authoritative(monkeypatch, fake_registry):
    """模块在跑时读实例（含 _state 实况），缓存不参与。"""
    live = _StubLiveModule()
    svc = _svc(monkeypatch, selected="fake_a", cache={"fake_a": {"alpha": 1}}, live=live)
    ok, cfg, err = svc.get_module_config({"module_id": "fake_a"})
    assert ok and err is None
    assert cfg["alpha"] == 9
    assert cfg["_state"] == {"running": True}


class _StubBadLiveModule:
    """违约模块：get_module_config 返回非 dict（接口契约写错）。"""

    ID = "fake_a"

    def get_module_config(self):
        return None


def test_live_instance_returning_non_dict_is_treated_as_empty(monkeypatch, fake_registry):
    """模块违约返回非 dict 时按空配置处理，不打断 GUI 的配置读取。"""
    svc = _svc(monkeypatch, selected="fake_a", live=_StubBadLiveModule())
    ok, cfg, err = svc.get_module_config({"module_id": "fake_a"})
    assert ok and err is None and cfg == {}


def test_other_module_running_does_not_hijack_read(monkeypatch, fake_registry):
    """跑的是别的模块时，读本模块配置走缓存/默认值，不去读那个实例。"""
    live = _StubLiveModule()  # ID == fake_a
    svc = _svc(monkeypatch, selected="fake_b", cache={"fake_b": {"gamma": True}}, live=live)
    _, cfg, _ = svc.get_module_config({"module_id": "fake_b"})
    assert cfg["gamma"] is True and "alpha" not in cfg


def test_live_config_reads_identity_and_instance_in_one_snapshot(monkeypatch, fake_registry):
    """实时配置必须一次读取（注册键, 实例）：分两次读会拼出 A 实例 + B 注册键。"""
    class _Live:
        def get_module_config(self):
            return {"beta": 2}

    class _Ctrl:
        @property
        def active_module(self):
            raise AssertionError("不得单独读活动实例")

        @property
        def current_module_id(self):
            raise AssertionError("不得单独读注册键")

        def active_module_snapshot(self):
            return ("fake_a", _Live())

    svc = _svc(monkeypatch, selected="fake_a")
    svc._controller = _Ctrl()
    ok, cfg, err = svc.get_module_config({"module_id": "fake_a"})
    assert ok and err is None and cfg["beta"] == 2


class _StubLiveWithoutClassId:
    """历史/外置插件形态：实例没有 ID 类属性，身份只有宿主注册键。"""

    def get_module_config(self):
        return {"alpha": 11}


def test_live_instance_without_class_id_is_authoritative(monkeypatch, fake_registry):
    """缺类 ID 的插件运行中仍按注册键路由到实例（身份不依赖实例属性）。"""
    live = _StubLiveWithoutClassId()
    svc = _svc(monkeypatch, selected="fake_a", live=live)
    svc._controller.current_module_id = "fake_a"
    ok, cfg, err = svc.get_module_config({"module_id": "fake_a"})
    assert ok and err is None
    assert cfg["alpha"] == 11


# ---------- 配置面迁移（旧键折算留给模块，core 不认模块字段）----------

class _FakeLegacy(_NoInstantiateModule):
    """旧存档键 macro_mode 折算成当前 drive_mode。"""

    ID = "fake_legacy"
    DEFAULT_MODULE_CONFIG = {"drive_mode": "depth"}

    def __init__(self, ctx=None):  # pragma: no cover
        raise AssertionError("迁移不得构造模块实例")

    @classmethod
    def normalize_config(cls, config):
        out = dict(config)
        if "macro_mode" in out:
            out["drive_mode"] = "macro" if out.pop("macro_mode") else "depth"
        return out


def test_base_normalize_config_is_identity():
    from maaracing_master.core.base import ActivityModule
    cfg = {"any": 1}
    assert ActivityModule.normalize_config(cfg) is cfg


def test_restore_profile_migrates_legacy_keys(monkeypatch):
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {_FakeLegacy.ID: _FakeLegacy})
    monkeypatch.setattr(sc, "module_expired", lambda mid: False)
    monkeypatch.setattr(sc, "_load_profile", lambda: {
        "module_config": {_FakeLegacy.ID: {"macro_mode": True}},
    })
    svc = _svc(monkeypatch, selected=_FakeLegacy.ID)
    svc._restore_profile()
    assert svc._module_config_cache == {_FakeLegacy.ID: {"drive_mode": "macro"}}


def test_set_config_migrates_legacy_keys(monkeypatch):
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {_FakeLegacy.ID: _FakeLegacy})
    svc = _svc(monkeypatch, selected=_FakeLegacy.ID)
    ok, cfg, err = svc.set_module_config({
        "module_id": _FakeLegacy.ID, "config": {"macro_mode": True},
    })
    assert ok and err is None
    assert cfg["drive_mode"] == "macro" and "macro_mode" not in cfg


# ---------- 合并态配置（显式接入的插件看完整组合）----------

class _FakeEffective(_NoInstantiateModule):
    """合并态夹具：直行档不保留录制，非法档回落直行。"""

    ID = "fake_effective"
    DEFAULT_MODULE_CONFIG = {"drive_mode": "straight", "record_mode": False}

    def __init__(self, ctx=None):  # pragma: no cover
        raise AssertionError("配置读写不得构造模块实例")

    @classmethod
    def normalize_config(cls, config):
        out = dict(config)
        if "drive_mode" in out and out["drive_mode"] not in ("straight", "depth"):
            out["drive_mode"] = "straight"
        return out

    @classmethod
    def normalize_effective_config(cls, config):
        out = dict(cls.DEFAULT_MODULE_CONFIG)
        out.update(config)
        if out["drive_mode"] not in ("straight", "depth"):
            out["drive_mode"] = "straight"
        out["record_mode"] = (bool(out.get("record_mode"))
                              and out["drive_mode"] != "straight")
        return out


class _FakeEffectiveOn(_FakeEffective):
    """合并态夹具：默认录制开，直行档必须联动关。"""

    ID = "fake_effective_on"
    DEFAULT_MODULE_CONFIG = {"drive_mode": "straight", "record_mode": True}

    @classmethod
    def config_summary(cls, config):
        return [f"record={config['record_mode']}"]


class _FakeLegacySparse(_NoInstantiateModule):
    """旧接口夹具：只有同时收到档位与数量时才钳制，单键补丁按原值保留。"""

    ID = "fake_legacy_sparse"
    DEFAULT_MODULE_CONFIG = {"profile": "eco", "limit": 30}

    def __init__(self, ctx=None):  # pragma: no cover
        raise AssertionError("配置读写不得构造模块实例")

    @classmethod
    def normalize_config(cls, config):
        out = dict(config)
        if "profile" in out and "limit" in out and out["profile"] == "eco":
            out["limit"] = min(int(out["limit"]), 30)
        return out


def test_effective_config_merges_single_key_patch(monkeypatch):
    """直行档下单键开录制被组合归一；随后只切档位不复活。"""
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {_FakeEffective.ID: _FakeEffective})
    monkeypatch.setattr(sc, "module_expired", lambda mid: False)
    svc = _svc(monkeypatch, selected=_FakeEffective.ID)

    _, cfg, _ = svc.set_module_config({
        "module_id": _FakeEffective.ID, "config": {"record_mode": True},
    })
    assert cfg["drive_mode"] == "straight" and cfg["record_mode"] is False

    _, cfg2, _ = svc.set_module_config({
        "module_id": _FakeEffective.ID, "config": {"drive_mode": "depth"},
    })
    assert cfg2["record_mode"] is False
    assert svc._module_config_cache[_FakeEffective.ID] == {
        "drive_mode": "depth", "record_mode": False}


def test_effective_config_normalizes_restored_slot(monkeypatch):
    """旧存档里的直行+录制组合在回填时归一，不留可复活状态。"""
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {_FakeEffective.ID: _FakeEffective})
    monkeypatch.setattr(sc, "module_expired", lambda mid: False)
    monkeypatch.setattr(sc, "_load_profile", lambda: {
        "module_config": {_FakeEffective.ID: {
            "drive_mode": "straight", "record_mode": True}},
    })
    svc = _svc(monkeypatch, selected=_FakeEffective.ID)
    svc._restore_profile()
    assert svc._module_config_cache == {_FakeEffective.ID: {
        "drive_mode": "straight", "record_mode": False}}


def test_restore_legacy_flat_effective_config(monkeypatch):
    """旧扁平存档回填只保留原有键：归一施加组合约束，但不补默认值。"""
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {_FakeEffective.ID: _FakeEffective})
    monkeypatch.setattr(sc, "module_expired", lambda mid: False)
    monkeypatch.setattr(sc, "_load_profile", lambda: {
        "module_config": {"module_id": _FakeEffective.ID, "record_mode": True},
    })
    svc = _svc(monkeypatch, selected=_FakeEffective.ID)
    svc._restore_profile()
    assert svc._module_config_cache == {_FakeEffective.ID: {"record_mode": False}}


def test_effective_single_key_patch_stays_sparse(monkeypatch):
    """单键提交只持久化该键（含联动修正），不把无关默认值写进存档。"""
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {_FakeEffective.ID: _FakeEffective})
    monkeypatch.setattr(sc, "module_expired", lambda mid: False)
    svc = _svc(monkeypatch, selected=_FakeEffective.ID)

    ok, _, err = svc.set_module_config({
        "module_id": _FakeEffective.ID, "config": {"record_mode": True},
    })
    assert ok and err is None
    assert svc._module_config_cache[_FakeEffective.ID] == {"record_mode": False}
    saved = svc.saved_profiles[-1]["module_config"][_FakeEffective.ID]
    assert saved == {"record_mode": False}, "存档是稀疏补丁，不是有效配置快照"


def test_effective_config_keeps_valid_recording_combo(monkeypatch):
    """合法录制组合原样保留：自动驾驶档 + 录制开。"""
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {_FakeEffective.ID: _FakeEffective})
    monkeypatch.setattr(sc, "module_expired", lambda mid: False)
    svc = _svc(monkeypatch, selected=_FakeEffective.ID)

    svc.set_module_config({"module_id": _FakeEffective.ID,
                           "config": {"drive_mode": "depth"}})
    _, cfg, _ = svc.set_module_config({
        "module_id": _FakeEffective.ID, "config": {"record_mode": True},
    })
    assert cfg["drive_mode"] == "depth" and cfg["record_mode"] is True
    assert svc._module_config_cache[_FakeEffective.ID] == {
        "drive_mode": "depth", "record_mode": True}


def test_effective_projection_keeps_declared_keys_and_defaults(monkeypatch):
    """投影供摘要与能力预检使用：默认值补齐、组合约束已施加。"""
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {_FakeEffective.ID: _FakeEffective})
    eff = sc._project_config(_FakeEffective.ID, {"record_mode": True})
    assert eff == {"drive_mode": "straight", "record_mode": False}


def test_effective_view_and_summary_share_projection(monkeypatch):
    """未运行时表单与摘要读同一份有效配置：联动修正不能被稀疏投影丢掉。

    夹具默认录制为开；提交只带档位时，存档只有档位（稀疏），但表单视图与
    摘要都必须看到直行档强制关录制的联动结果。
    """
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {_FakeEffectiveOn.ID: _FakeEffectiveOn})
    monkeypatch.setattr(sc, "module_expired", lambda mid: False)
    svc = _svc(monkeypatch, selected=_FakeEffectiveOn.ID)

    svc.set_module_config({"module_id": _FakeEffectiveOn.ID,
                           "config": {"drive_mode": "straight"}})
    _, cfg, _ = svc.get_module_config({"module_id": _FakeEffectiveOn.ID})
    assert cfg["record_mode"] is False, "表单视图必须是有效配置"
    assert cfg["_summary"] == ["record=False"], "摘要与表单同源"


def test_legacy_hook_keeps_sparse_single_key_patch(monkeypatch):
    """未接入合并态的外置插件：单键 limit=60 保持 60，不被默认值合并改写。"""
    monkeypatch.setattr(sc, "MODULE_REGISTRY", {_FakeLegacySparse.ID: _FakeLegacySparse})
    monkeypatch.setattr(sc, "module_expired", lambda mid: False)
    svc = _svc(monkeypatch, selected=_FakeLegacySparse.ID)

    _, cfg, _ = svc.set_module_config({
        "module_id": _FakeLegacySparse.ID, "config": {"limit": 60},
    })
    assert cfg["limit"] == 60
    assert svc._module_config_cache[_FakeLegacySparse.ID] == {"limit": 60}


# ---------- 真实模块的回归锁（缺插件注册时跳过）----------

@pytest.mark.skipif(
    not (_OK and "infinite_drive" in sc.MODULE_REGISTRY),
    reason="真实插件未注册（依赖缺失时 registry 会跳过该插件）",
)
def test_real_modules_declare_their_config_surface():
    """真实模块必须自述配置面：core 白名单读到的键与模块声明一致（不多不少）。

    无限驾驶的驾驶模式与录制开关都需要经过 core 持久化和回填。
    """
    from maaracing_master.core.registry import MODULE_REGISTRY as real_registry
    cls = real_registry["infinite_drive"]

    declared = set(cls.DEFAULT_MODULE_CONFIG)
    assert declared == {"drive_mode", "record_mode", "round_total"}, \
        "配置面变化时同步更新期望集"
    # 配置面的键与模块实际接受/返回的键必须一致（不多不少）
    keys = set(sc._module_config_defaults("infinite_drive"))
    assert keys == declared
