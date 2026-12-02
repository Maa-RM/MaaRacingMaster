# -*- coding: utf-8 -*-
"""启动器版本检查的结论判定（#112）。

三种结论互斥，只有启动器日志能区分，窗口外观不足以判断：
  正常/待更新 → `Final download config:` 的下一行 JSON；
  启动器自身过旧 → `Launcher version, remote: R, local: L` 后进 `UpdateLauncher` 状态；
  清单取不到   → `get patch list exception`。

本文件锁四件事：
1. 三种结论各走各的返回值，不压成同一个失败态；
2. 启动器自更新**早退**（这条路径等不到补丁清单，等满窗口只是白等）；
3. 清单异常不早退——期间清单补上仍按正常结论返回（它是可重试的）；
4. 只采本轮拉起后的新行，上一场会话的结论不参与判定。
"""
from __future__ import annotations

import threading
import time

from maaracing_master.core import game_process as gp


def _check_with_log(monkeypatch, tmp_path, seed: str,
                    writes: list[tuple[float, str]],
                    timeout_s: float) -> tuple[dict | None, float]:
    """扮一次「拉起启动器 → 日志逐段写入 → 等结论」。

    返回 (结论, 实际耗时)。seed 是拉起前已有的旧日志行（必须被忽略）。
    """
    path = tmp_path / "Log.txt"
    path.write_text(seed, encoding="utf-8")
    monkeypatch.setattr(gp, "launcher_log_path", lambda: path)

    def _writer():
        time.sleep(0.4)  # 让 wait_launcher_check 先把旧行记成基线
        for delay, text in writes:
            time.sleep(delay)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(text)

    w = threading.Thread(target=_writer, daemon=True)
    w.start()
    t0 = time.monotonic()
    result = gp.wait_launcher_check(None, timeout_s=timeout_s)
    elapsed = time.monotonic() - t0
    w.join(timeout=1.0)
    return result, elapsed


_SEED = "[11:00:00] 上一场会话的旧行\n"


def test_patch_list_with_empty_update_list(monkeypatch, tmp_path):
    """无更新：清单为空即「可直启」，与「补丁刚装好」同一个信号。"""
    result, _ = _check_with_log(
        monkeypatch, tmp_path, _SEED,
        [(0, "[2026-12-02 12:00:00]: Final download config:\n"
            "[2026-12-02 12:00:00]: {'size': 0, 'update_list': [], 'new_list': []}\n")],
        timeout_s=3.0)
    assert result == {"kind": "patch_list", "update_needed": False,
                      "size": 0, "files": 0}


def test_patch_list_with_updates(monkeypatch, tmp_path):
    result, _ = _check_with_log(
        monkeypatch, tmp_path, _SEED,
        [(0, "[2026-12-02 12:00:00]: Final download config:\n"
            "[2026-12-02 12:00:00]: {'size': 1715000000, "
            "'update_list': ['a.pak', 'b.dll'], 'new_list': []}\n")],
        timeout_s=3.0)
    assert result == {"kind": "patch_list", "update_needed": True,
                      "size": 1_715_000_000, "files": 2}


def test_launcher_self_update_returns_early_with_versions(monkeypatch, tmp_path):
    """进 `UpdateLauncher` 后不会再有补丁清单：必须在窗口内早退，带上版本对。"""
    result, elapsed = _check_with_log(
        monkeypatch, tmp_path, _SEED,
        [(0, "[2026-12-02 11:32:33]: Launcher version, remote: 1.0.53, local: 1.0.52\n"),
         (0.05, "[2026-12-02 11:32:35]: set launcher state: "
                "LaunchStateEnum.UpdateLauncher\n")],
        timeout_s=3.0)
    assert result == {"kind": "launcher_self_update",
                      "remote": "1.0.53", "local": "1.0.52"}
    assert elapsed < 1.5, "自更新状态是死路，不该等满检查窗口"


def test_patch_list_exception_waits_full_window_then_reports(monkeypatch, tmp_path):
    """清单取不到：等满窗口仍无清单才收，结论单独一条（可重试的那类）。"""
    result, elapsed = _check_with_log(
        monkeypatch, tmp_path, _SEED,
        [(0, "[2026-12-02 11:32:40]: get patch list exception: connection reset\n")],
        timeout_s=0.8)
    assert result == {"kind": "patch_list_failed"}
    assert elapsed >= 0.75, "异常是可重试的，不能一见异常就判死"


def test_exception_then_config_is_still_normal(monkeypatch, tmp_path):
    """异常之后启动器自己补上了清单：按正常结论返回，不吞掉可用的结果。"""
    result, _ = _check_with_log(
        monkeypatch, tmp_path, _SEED,
        [(0, "[2026-12-02 11:32:40]: get patch list exception: connection reset\n"),
         (0.6, "[2026-12-02 11:32:50]: Final download config:\n"
               "[2026-12-02 11:32:50]: {'size': 0, 'update_list': []}\n")],
        timeout_s=3.0)
    assert result["kind"] == "patch_list" and result["files"] == 0


def test_cursor_taken_before_spawn_catches_early_lines(monkeypatch, tmp_path):
    """启动器在拉起函数返回前就写完结论，也必须算本轮的。

    游标在拉起之后才建立的话，这几行会被当成旧日志丢掉，检查只能白等满窗口——
    #112 的「自更新仍报超时」正是这个时序缺口。
    """
    path = tmp_path / "Log.txt"
    path.write_text(_SEED, encoding="utf-8")
    monkeypatch.setattr(gp, "launcher_log_path", lambda: path)

    cursor = gp.launcher_log_cursor()  # 拉起之前取游标
    with path.open("a", encoding="utf-8") as fh:
        fh.write("[2026-12-02 11:32:33]: Launcher version, remote: 1.0.53, local: 1.0.52\n"
                 "[2026-12-02 11:32:35]: set launcher state: LaunchStateEnum.UpdateLauncher\n")

    t0 = time.monotonic()
    result = gp.wait_launcher_check(None, timeout_s=1.0, cursor=cursor)
    elapsed = time.monotonic() - t0
    assert result == {"kind": "launcher_self_update",
                      "remote": "1.0.53", "local": "1.0.52"}
    assert elapsed < 0.6, "结论已在拉起期间写完，不该再等满窗口"


def test_only_lines_written_after_spawn_count(monkeypatch, tmp_path):
    """上一场会话留下的「自更新」与「清单」都不参与本轮判定。

    `_LauncherLogTail` 的基线是拉起时的快照；旧行若被算进来，就会把一次正常的
    检查误判成「启动器过旧」。
    """
    seed = ("[2026-12-02 10:00:00]: Launcher version, remote: 9.9.9, local: 1.0.52\n"
            "[2026-12-02 10:00:01]: set launcher state: "
            "LaunchStateEnum.UpdateLauncher\n"
            "[2026-12-02 10:00:02]: Final download config:\n"
            "[2026-12-02 10:00:02]: {'size': 1, 'update_list': ['old.pak']}\n")
    result, _ = _check_with_log(
        monkeypatch, tmp_path, seed,
        [(0, "[2026-12-02 12:00:00]: Final download config:\n"
            "[2026-12-02 12:00:00]: {'size': 0, 'update_list': []}\n")],
        timeout_s=3.0)
    assert result == {"kind": "patch_list", "update_needed": False,
                      "size": 0, "files": 0}
