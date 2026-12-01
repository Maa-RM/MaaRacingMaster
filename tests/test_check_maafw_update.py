# -*- coding: utf-8 -*-
"""MaaFW 版本巡检的版本比较与判据（不触网：网络入口由调用方注入）。"""
from __future__ import annotations

import pytest

from tools import check_maafw_update as cm


def test_parse_version_shapes():
    """常规三段、两位、带 v 前缀与预发布后缀都要认；认不出的形状不猜。"""
    assert cm.parse_version("5.12.3") == ((5, 12, 3), False)
    assert cm.parse_version("v5.16") == ((5, 16), False)
    assert cm.parse_version("6.0.0b3") == ((6, 0, 0), True)
    assert cm.parse_version("6.0.0-rc1") == ((6, 0, 0), True)
    assert cm.parse_version("not-a-version") is None


def test_compare_orders_numbers_and_phases():
    """数字段缺位补零；同号时预发布早于稳定版；预发布之间按阶段与序号排。"""
    assert cm.compare("5.12.3", "5.16.1") == -1
    assert cm.compare("5.16", "5.16.1") == -1
    assert cm.compare("5.16.1", "5.16.1") == 0
    assert cm.compare("6.0.0", "6.0.0b3") == 1
    assert cm.compare("6.0.0b3", "6.0.0a1") == 1
    assert cm.compare("6.0.0rc1", "6.0.0b3") == 1


def test_pick_versions_splits_stable_and_prerelease():
    """稳定版与预发布分开取最大值，预发布不得冒充稳定版。"""
    stable, pre = cm.pick_versions(["5.12.3", "5.16.1", "6.0.0a1", "6.0.0b3", "6.0.0b1"])
    assert stable == "5.16.1"
    assert pre == "6.0.0b3"

    stable, pre = cm.pick_versions(["5.12.3", "5.13.0"])
    assert (stable, pre) == ("5.13.0", None)


def test_verdict_warns_when_pinned_is_behind():
    """锁定落后稳定版 = 警告，且文案必须同时带上两个版本号，便于直接判断差距。"""
    level, msg = cm.build_verdict("5.12.3", "5.16.1", None)
    assert level == "warn"
    assert "5.12.3" in msg and "5.16.1" in msg


def test_verdict_silent_when_pinned_is_current():
    """原本正常的场景：锁定即最新稳定版 → 不报警（回归锁，只测失败例不算修完）。"""
    level, msg = cm.build_verdict("5.16.1", "5.16.1", None)
    assert level == "ok"
    assert "已是上游稳定版" in msg


def test_verdict_mentions_prerelease_without_warning():
    """跨大版本预发布只做说明，不升级为警告——要不要跟新大版本是人的判断。"""
    level, msg = cm.build_verdict("5.16.1", "5.16.1", "6.0.0b3")
    assert level == "ok"
    assert "6.0.0b3" in msg


def test_verdict_skips_when_upstream_unknown():
    """查不到稳定版时不判断，也不报警。"""
    level, msg = cm.build_verdict("5.12.3", None, None)
    assert level == "ok"
    assert "跳过" in msg


def test_read_pinned_requires_lock_line(tmp_path):
    """锁定清单缺行要报错：巡检没有判据时不能假装绿。"""
    good = tmp_path / "lock.txt"
    good.write_text("maafw==5.12.3\nvgamepad==0.1.0\n", encoding="utf-8")
    assert cm.read_pinned(good) == "5.12.3"

    bad = tmp_path / "bad.txt"
    bad.write_text("maafw>=5.11.1,<6\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        cm.read_pinned(bad)


def test_fetch_failure_degrades_to_notice(monkeypatch, capsys):
    """上游不可用只发说明、退出码仍为 0——上游抖动不该变成一次红灯。"""
    def boom(*_a, **_kw):
        raise OSError("connection reset")
    monkeypatch.setattr(cm, "fetch_release_versions", boom)
    assert cm.main([]) == 0
    out = capsys.readouterr().out
    assert "::notice" in out and "跳过巡检" in out


def test_fully_yanked_release_is_not_an_upgrade_target(monkeypatch):
    """整版被撤回（文件还在、全标 yanked）不算更新：否则 CI 会提示升到撤回版。"""
    import json

    payload = {"releases": {
        "5.12.3": [{"yanked": False}],
        "5.16.1": [{"yanked": True}, {"yanked": True}],   # 全撤
        "5.14.0": [{"yanked": False}, {"yanked": True}],  # 还有一个可用文件
        "0.0.1": [],                                       # 占位，没有任何文件
    }}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self):
            return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(cm.urllib.request, "urlopen", lambda *_a, **_kw: _Resp())
    versions = cm.fetch_release_versions()
    assert sorted(versions) == ["5.12.3", "5.14.0"]

    newest_stable, _ = cm.pick_versions(versions)
    assert newest_stable == "5.14.0"
    # 锁定 5.14.0 时不得因为一个已撤回的 5.16.1 报警。
    assert cm.build_verdict("5.14.0", newest_stable, None)[0] == "ok"
