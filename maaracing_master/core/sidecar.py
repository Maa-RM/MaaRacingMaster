#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MaaRM Python sidecar —— 唯一业务后端（stdin/stdout JSONL RPC）。

通道契约（与 Step 2 契约测试一致）：
    stdin  = JSONL request only
    stdout = JSONL response/event only（协议专用，入口处强制隔离 print）
    stderr = diagnostics/log only

线程模型：
    main thread → stdin reader（逐行读，立即派发，绝不阻塞）
    handler     → 每个 request 独立线程执行；start 只做校验 + 起 worker，立即响应
    response    → stdout 带写锁

方法（JSONL RPC，供 MaaRacingMaster.Shell.exe 前端调用）：
    get_initial_state / set_run_queue / set_start_from / get_status / start / stop
    / fetch_logs / close / shutdown
    get_debug_state / set_debug_mode / set_peep / set_click_mode（调试页）
    get_registry_optimizations / set_registry_optimization（启动体检：注册表权限优化中心）
    set_optimization_prompt_ignored（按项忽略/恢复启动提醒，profile 持久化）

运行：python -u -m maaracing_master.core.sidecar
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO, cast
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from maaracing_master import __display_version__, __version__
from maaracing_master.core import (
    achievement,
    maa_option,
    opencv_utf8_patch,  # noqa: F401  中文路径读写兼容，须先于任何 cv2 存图生效
    process_priority,
)
from maaracing_master.core.base import declares_dashboard, overrides_classmethod
from maaracing_master.core.builtin_steps import (
    BUILTIN_STEPS,
    CloseGameStep,
)
from maaracing_master.core.config_ui_contract import (
    normalize_condition,
    normalize_config_ui,
    normalize_status,
    normalize_summary,
)
from maaracing_master.core.controller import MaaRacingMasterController
from maaracing_master.core.covers import cover_url_for, default_cover_url
from maaracing_master.core.dashboard_contract import (
    DASHBOARD_CONTRACT_VERSION,
    DashboardContractError,
    normalize_dashboard,
)
from maaracing_master.core.logger import Logger, logger
from maaracing_master.core.paths import (
    config_dir,
    data_dir,
    debug_dir,
    framework_dir,
    logs_dir,
    user_data_dir,
    webview2_dir,
)
from maaracing_master.core.perf_contract import all_missing, normalize, rows_for
from maaracing_master.core.perf_sampler import build_perf_payload, ensure_perf_sampler_started, perf_sampler
from maaracing_master.core.registry import (
    MODULE_REGISTRY,
    check_required_assets,
    get_module_info,
    load_plugin_ref,
    module_expired,
    plugin_declared_ref,
    plugin_declared_value,
)
from maaracing_master.core.remote_meta import (
    CNB_REPO,
    EXTERNAL_TARGETS,
    GITHUB_REPO,
    is_expired,
    is_openable_url,
    parse_announcement,
    parse_release,
    resolve_download_page,
)
from maaracing_master.core.window_utils import ensure_dpi_aware, has_physical_controller

# 协议转移用 stderr：_StdoutGuard 把误写 stdout 的第三方 print 转移到这里。
# sys.__stderr__ 类型上可为 None，但运行期解释器必有该流；cast 后复用同一引用。
_STDERR = cast(TextIO, sys.__stderr__)

# --------------------------------------------------------------------------
# 用户偏好持久化（profile）：%APPDATA%/MaaRacingMaster/config/profile.json
# 只写/读本程序自己管理的键；文件里出现未知类/键一律忽略，绝不因此崩溃。
# --------------------------------------------------------------------------
_PROFILE_FILENAME = "profile.json"

# ---------- 首次引导状态 ----------
# 声明文案版本：文案变更时递增，旧版本同意记录失效，下次启动重新弹声明。
_ONBOARDING_TERMS_VERSION = "2026-11-A"
# 引导步骤 id：与前端引导步骤一一对应。前端增删步骤必须同步本表，
# 未知 id 的写入会被拒绝（避免拼错的步骤悄悄写进 profile）。
_ONBOARDING_STEPS = (
    "manage",
    "add_start_game",
    "add_close_game",
    "confirm",
    "open_settings",
    "open_env",
)
# 默认选中模块：**不硬编码任何具体模块 id**——预选注册顺序里第一个仍在有效期内的模块，
# 全部不可用时不预选（GUI「（空）」承担该状态）。写死某个活动会把该活动固化成特权模块，
# 且它退役后常量即悬空；core 也不得出现模块 id 字面量。
# 模块配置的键白名单不在这里定义：它由各模块类的 DEFAULT_MODULE_CONFIG 声明
# （配置面由模块自述，见 ActivityModule 的契约）。core 不得出现任何模块的字段名
# ——否则每加一个配置项都要回头改这里。

# 注册表权限优化项注册表（数据驱动：新增优化项只改这里，前后端体检/设置页自动生效）。
# 字段语义：
#   kind = "dword"（写 DWORD 值，单 path）
#        | "noopenwith"（写/删 NoOpenWith REG_SZ，paths 多路径）
#        | "protocol_command"（给孤儿协议补空 shell\open\command 处理程序 + NoOpenWith 双保险，
#          paths 多路径；恢复时删 NoOpenWith 并逐层删回 shell 子树——实测 NoOpenWith 单独
#          写入管不住「协议已注册但无处理程序 → 弹 Store 推荐」的路径，空 command 才是阻断键）。
#   optimized = 期望写入的"优化值"（本程序推荐态）；default = 系统默认值（值缺失时按此判定）。
#   options/apply_label/restore_label = 前端展示文案（不同 kind 的可选值语义不同，由后端下发）。
#   needs_admin = 写入是否需要管理员（HKLM 项）；发布版 sidecar 经 MaaRacingMaster.Shell UAC 提权可写，
#   开发模式非管理员终端写入会失败并返回明确错误。
#   appx_absent = 仅 protocol_command：目标应用（如 Microsoft.XboxGamingOverlay）包注册
#   存在时该项"无需优化"（协议有真实处理程序不会弹窗，写空 command 反而拦截正常唤起），
#   前端按 available 字段展示，体检自动跳过。
_REGISTRY_OPTIMIZATIONS = (
    {
        "id": "gamedvr_appcapture",
        "kind": "dword",
        "name": "Xbox 后台捕获（ms-gamebar 弹窗）",
        "effect": "关闭 Xbox Game Bar 后台捕获，杜绝游戏启动时 ms-gamebar 窗口抢焦点",
        "hive": "HKCU",
        "path": r"SOFTWARE\Microsoft\Windows\CurrentVersion\GameDVR",
        "value_name": "AppCaptureEnabled",
        "optimized": 0,
        "default": 1,
        "needs_admin": False,
        "options": {"0": "关闭（推荐）", "1": "开启（系统默认）"},
        "apply_label": "优化（写 0）",
        "restore_label": "恢复系统默认（写 1）",
        "detail": "写 0 后 Game Bar 后台录制停用；Win+G 手动打开不受影响；不涉及 Xbox 服务。",
    },
    {
        "id": "controller_nav",
        "kind": "dword",
        "name": "手柄 UI 导航（打字弹手柄虚拟键盘）",
        "effect": "关闭 Windows「手柄→界面按键」映射，杜绝文本框聚焦时自动弹手柄虚拟键盘",
        "hive": "HKLM",
        "path": r"SOFTWARE\Microsoft\Input\Settings\ControllerProcessor\ControllerToVKMapping",
        "value_name": "Enabled",
        "optimized": 0,
        "default": 1,
        "needs_admin": True,
        "options": {"0": "关闭（推荐）", "1": "开启（系统默认）"},
        "apply_label": "优化（写 0）",
        "restore_label": "恢复系统默认（写 1）",
        "detail": "写 0 后开始菜单/任务栏等 Windows 界面不再响应手柄导航；游戏内手柄操作不受影响；"
                  "想恢复手柄操作 Windows 可改回 1。",
    },
    {
        "id": "msgamebar_protocol",
        "kind": "protocol_command",
        "name": "ms-gamebar 协议弹窗（获取应用对话框）",
        "effect": "为已卸载的 Xbox Game Bar 的孤儿协议补空处理程序，杜绝 Win11 游戏运行中"
                  "点击任务栏游戏图标时弹『获取打开此 ms-gamebar 链接的应用』",
        "hive": "HKCU",
        "path": r"Software\Classes\ms-gamebar",
        "paths": (
            r"Software\Classes\ms-gamebar",
            r"Software\Classes\ms-gamebarservices",
        ),
        "value_name": "NoOpenWith",
        "optimized": 0,
        "default": 1,
        "needs_admin": False,
        "appx_absent": "Microsoft.XboxGamingOverlay",
        "options": {"0": "屏蔽弹窗（推荐）", "1": "恢复系统默认"},
        "apply_label": "屏蔽弹窗（补空处理程序）",
        "restore_label": "恢复默认（会弹窗）",
        "detail": "Win11 会把游戏窗口的任务栏图标点击当作『激活游戏』，并经 ms-gamebar: 协议"
                  "尝试拉起 Game Bar；Game Bar 卸载后协议注册残留（只有 URL Protocol、无"
                  " shell\\open\\command 处理程序），于是弹『获取应用』对话框（与手柄导航无关，"
                  "关闭手柄导航仍会触发）。补空 shell\\open\\command 后协议调用静默结束"
                  "（NoOpenWith 一并写入双保险），恢复默认即删除上述写入；重新安装 Game Bar"
                  " 后本项自动显示为无需处理。",
    },
)


def _read_reg_dword(hive: str, path: str, value_name: str):
    """读注册表 DWORD 值；键/值缺失返回 None，其他 OSError 抛给调用方处理。"""
    try:
        import winreg
    except ImportError:
        return None  # 非 Windows：调用方按"无优化项"处理
    h = winreg.HKEY_CURRENT_USER if hive == "HKCU" else winreg.HKEY_LOCAL_MACHINE
    try:
        with winreg.OpenKey(h, path) as key:
            value, _vtype = winreg.QueryValueEx(key, value_name)
    except FileNotFoundError:
        return None
    return value


def _reg_value_exists(hive: str, path: str, value_name: str) -> bool:
    """检查注册表值是否存在（用于 NoOpenWith 等空 REG_SZ 标记值）。"""
    try:
        import winreg
    except ImportError:
        return False
    h = winreg.HKEY_CURRENT_USER if hive == "HKCU" else winreg.HKEY_LOCAL_MACHINE
    try:
        with winreg.OpenKey(h, path) as key:
            winreg.QueryValueEx(key, value_name)
    except (FileNotFoundError, OSError):
        return False
    return True


def _protocol_command_exists(hive: str, path: str) -> bool:
    """协议是否已有 shell\\open\\command 处理程序（子键存在即算，值可为空串=空处理程序）。"""
    try:
        import winreg
    except ImportError:
        return False
    h = winreg.HKEY_CURRENT_USER if hive == "HKCU" else winreg.HKEY_LOCAL_MACHINE
    try:
        with winreg.OpenKey(h, path + r"\shell\open\command"):
            pass
    except (FileNotFoundError, OSError):
        return False
    return True


def _delete_protocol_shell_tree(hive: str, path: str) -> None:
    """删除协议键下我们补的 shell\\open\\command 子树（自底向上，缺层幂等）。

    安全阀：command 默认值非空 = 存在真实处理程序（可能非本程序所写），不删。
    """
    try:
        import winreg
    except ImportError:
        return
    h = winreg.HKEY_CURRENT_USER if hive == "HKCU" else winreg.HKEY_LOCAL_MACHINE
    cmd_path = path + r"\shell\open\command"
    try:
        with winreg.OpenKey(h, cmd_path) as key:
            default_value, _vtype = winreg.QueryValueEx(key, "")
    except (FileNotFoundError, OSError):
        return  # 子树不存在（或读不到）= 已是目标状态
    if default_value:
        return
    for sub in (cmd_path, path + r"\shell\open", path + r"\shell"):
        try:
            winreg.DeleteKey(h, sub)
        except (FileNotFoundError, OSError):
            pass


# UWP 包注册探测点：HKCU 当前用户已注册包仓库 = Get-AppxPackage 的同源数据，
# 也是协议处理程序的 per-user 解析依据。不能用 HKLM AppxAllUserStore\Applications：
# 那是 staged 清单，用户 Remove-AppxPackage 后仍留残留条目，会把已卸载误判为已安装。
_APPX_PROBE_PATHS = (
    ("HKCU", r"Software\Classes\Local Settings\Software\Microsoft\Windows"
             r"\CurrentVersion\AppModel\Repository\Packages"),
)


def _appx_package_registered(package_id_prefix: str) -> bool:
    """按包族名前缀（如 Microsoft.XboxGamingOverlay）探测 UWP 包是否已注册/安装。"""
    try:
        import winreg
    except ImportError:
        return False
    for hive, path in _APPX_PROBE_PATHS:
        h = winreg.HKEY_CURRENT_USER if hive == "HKCU" else winreg.HKEY_LOCAL_MACHINE
        try:
            with winreg.OpenKey(h, path) as key:
                for i in range(winreg.QueryInfoKey(key)[0]):
                    if winreg.EnumKey(key, i).startswith(package_id_prefix + "_"):
                        return True
        except (FileNotFoundError, OSError):
            continue  # 探测点缺失（老系统/精简系统）→ 换下一个探测点
    return False


# 设置页「调试文件夹」面板的统计对象：键 / 中文说明 / 路径解析函数。
# 顺序即面板显示顺序；路径一律经 paths 模块取，不在这里拼字符串——目录真源只有一处。
_USER_DATA_CATEGORIES = (
    ("debug", "调试截图与录制语料", debug_dir),
    ("data", "业务数据与数据库", data_dir),
    ("framework", "MAA 框架日志与缓存", framework_dir),
    ("logs", "会话日志", logs_dir),
    ("config", "偏好与选项", config_dir),
    ("webview2", "界面浏览器缓存（着色器与资料分区）", webview2_dir),
)


def _dir_usage(path: Path) -> tuple:
    """统计目录占用，返回 (字节数, 文件数)。

    必须用 scandir 的 entry.stat()：Windows 目录枚举本身就把文件大小一起返回，
    entry.stat() 直接读这份数据、不再发起系统调用。换成 os.walk + os.path.getsize
    等于「枚举一遍 + 每个文件再问一次大小」，本机 3.6 万个文件从 0.06s 涨到 4.5s
    （实测，2026-10-26）。符号链接与目录联接跳过，避免重复统计或绕圈。
    目录缺失、不可读一律按 0 计：面板只做展示，不为统计失败弹错。
    """
    total = 0
    files = 0
    stack = [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_symlink():
                            continue
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total, files


def _get_ignored_prompt_ids() -> list:
    """已忽略启动提醒的优化项 id 列表（profile 持久化）。按项忽略：新增优化项不受影响。"""
    ids = _load_profile().get("ignored_optimization_prompts")
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def _set_ignored_prompt_ids(ids: list) -> None:
    _save_profile({"ignored_optimization_prompts": ids})


def _profile_path() -> Path:
    """profile 文件路径：配置目录（%APPDATA%/MaaRacingMaster/config/ 下）。"""
    return config_dir() / _PROFILE_FILENAME


def _load_profile() -> dict:
    """安全读取 profile：文件缺失/损坏/非 dict/IO 异常，一律返回空 dict，不抛异常。"""
    try:
        with open(_profile_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 —— 容错：读不了就当作无偏好
        return {}


# 落盘互斥：GUI 的每个请求都在自己的线程里跑，拖排序/改配置/切开关可能同时在写
# 同一份 profile。共用同一个临时文件时，后写者会撞上前写者未关闭的句柄
# （Windows 报「另一个程序正在使用此文件」），表现为「改了没保存」。
_PROFILE_WRITE_LOCK = threading.Lock()

# 引导状态的读改写锁：每次事件都是「读整段 → 改一项 → 写整段」，两笔并发事件
# 各自读到旧值会互相覆盖（例如两步几乎同时完成，只剩一步）。与落盘锁分开，
# 因为 _save_profile 内部还要再取落盘锁。
_ONBOARDING_LOCK = threading.RLock()


def _save_profile(partial: dict) -> bool:
    """原子写 profile：仅更新 partial 提供的段，其余段（含未知键）原样保留。

    - **串行化**：所有写入走同一把锁，临时文件名再带线程号——并发写不再互相踩；
    - **重试**：杀软/索引服务偶发占用目标文件，短暂退避后重试几次；
    - 写失败不抛异常（仅记 WARNING 并返回 False），不得弹「保存成功」类伪回执，
      调用方须据此决定是否回滚内存态并报错。
    """
    path = _profile_path()
    tmp = None
    with _PROFILE_WRITE_LOCK:
        try:
            merged = _load_profile()            # 先并合再写，避免覆盖其它写入的数据
            merged.update(partial)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(merged, f, ensure_ascii=False, indent=2)
            last: Exception | None = None
            for _ in range(5):
                try:
                    tmp.replace(path)           # 原子替换，防半写文件
                    return True
                except PermissionError as exc:
                    last = exc
                    time.sleep(0.05)
            raise last if last else RuntimeError("replace failed")
        except Exception as exc:  # noqa: BLE001
            logger.log(f"[sidecar] 偏好落盘失败: {exc!r}", "WARNING")
            return False
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass


def _legacy_user_from_profile(profile: dict) -> bool:
    """这份存档是不是「升级上来的老用户」。

    写进 onboarding 段的结论优先（同意声明时固定，之后存档多出引导段也不翻案）；
    段里没有结论时，按「有业务数据、没有引导进度」判老用户。
    """
    raw = profile.get("onboarding")
    if isinstance(raw, dict) and "existing_user" in raw:
        return bool(raw.get("existing_user"))
    return bool(profile.get("run_queue") or profile.get("module_config") or profile.get("debug"))


def _apply_framework_policy() -> None:
    """启动时写入框架侧固定落盘策略，并把文本日志的轮转备份压到体积上限。

    与界面两项调试开关无关：那两个开关只管应用自己的调试语料与会话日志。策略
    须在首次 `Toolkit.init_option()` 之前写好；写失败只记一笔，不拦启动。
    """
    if maa_option.apply_policy() is None:
        logger.log("框架落盘策略写入失败，框架按既有配置运行", "WARNING")
    try:
        removed, freed = maa_option.prune_log_backups()
    except Exception:  # noqa: BLE001 —— 清理尽力而为，不拦启动
        return
    if removed:
        logger.log(f"框架日志备份清理：删除 {removed} 个文件，释放 {freed // (1024 ** 2)}MB", "INFO")


def _parse_module_config_slots(mc: object) -> dict[str, dict]:
    """把 profile 的 module_config 段解析成「模块 id → 配置 dict」的多槽形态。

    兼容两种格式，判别依据是段内是否存在**字符串值**的 ``module_id`` 键：
      - 新：``{"module_a": {"max_daily_loops": 50}, "module_b": {...}}``
      - 旧（单槽 flat）：``{"module_id": "module_a", "max_daily_loops": 50}``

    无法归槽的内容（类型不符、键不是字符串）一律丢弃：多槽下"猜一个模块替它收下"
    会把 A 模块的字段名塞进 B 模块的槽，不收比收错好。
    """
    if not isinstance(mc, dict):
        return {}
    mid = mc.get("module_id")
    if isinstance(mid, str):
        return {mid: {k: v for k, v in mc.items() if k != "module_id"}}
    return {k: dict(v) for k, v in mc.items() if isinstance(k, str) and isinstance(v, dict)}


def _module_config_defaults(module_id: str) -> dict:
    """模块声明的配置面：键集合与默认值（``DEFAULT_MODULE_CONFIG``，真源在模块类）。

    **静态读取，不创建实例**：读配置不得执行模块代码——否则"看一眼配置"就会跑一遍
    模块的 ``__init__``，而"构造函数里有副作用（起线程、开文件）"本身是合理的事。
    键白名单取自这里，所以新增配置项只要写进模块的声明就自动可持久化。

    内置步骤（启动游戏 / 关闭游戏）同样在这里给出配置面：任务列表里两种步骤共用
    一套配置读写通路，前端不需要为"步骤"另开一条分支。
    """
    if module_id in BUILTIN_STEPS:
        return dict(BUILTIN_STEPS[module_id].DEFAULT_CONFIG)
    cls = MODULE_REGISTRY.get(module_id)
    defaults = getattr(cls, "DEFAULT_MODULE_CONFIG", None)
    return dict(defaults) if isinstance(defaults, dict) else {}


def _step_ids() -> frozenset[str]:
    """任务列表允许出现的全部 id：活动模块 + 内置步骤。"""
    return frozenset(MODULE_REGISTRY) | frozenset(BUILTIN_STEPS)


def _normalize_module_config(module_id: str, config: dict) -> dict:
    """让模块把旧键折算成当前配置面、并施加档位不变量；失败按原样继续。"""
    cls = MODULE_REGISTRY.get(module_id)
    fn = getattr(cls, "normalize_config", None) if cls is not None else None
    if not callable(fn):
        return config
    try:
        out = fn(dict(config))
    except Exception as exc:  # noqa: BLE001 —— 归一失败不阻断配置读取/写入
        logger.log(f"[模块配置] {module_id} 配置归一失败，按原样继续: {exc!r}", "WARNING")
        return config
    return out if isinstance(out, dict) else config


def _normalize_effective_config(module_id: str, config: dict) -> dict:
    """完整键集上的有效配置；只对显式覆盖该接口的插件调用。

    与 ``_normalize_module_config`` 的稀疏补丁归一分开：这里的入参已经包含默认
    值与已存槽，模块可以据此施加「单键更新也要看组合」的约束。
    """
    cls = MODULE_REGISTRY.get(module_id)
    fn = getattr(cls, "normalize_effective_config", None) if cls is not None else None
    if not callable(fn):
        return config
    try:
        out = fn(dict(config))
    except Exception as exc:  # noqa: BLE001 —— 归一失败不阻断配置读取/写入
        logger.log(f"[模块配置] {module_id} 有效配置归一失败，按原样继续: {exc!r}", "WARNING")
        return config
    return out if isinstance(out, dict) else config


def _uses_effective_config(module_id: str) -> bool:
    """模块是否显式接入合并态配置（覆盖了 ``normalize_effective_config``）。

    未接入的插件保持原稀疏槽语义：单键补丁只带提交键，不做默认值合并。
    不继承 ``ActivityModule`` 的测试夹具/旧式注册项按未接入处理。
    """
    cls = MODULE_REGISTRY.get(module_id)
    if cls is None:
        return False
    try:
        return overrides_classmethod(cls, "normalize_effective_config")
    except AttributeError:
        return False


def _project_config(module_id: str, config: dict) -> dict:
    """有效配置投影：默认值 ∪ 归一结果 → 只保留该模块声明的键。

    摘要等派生信息只认这份数据（旧键已折算、未知键已剔除、默认值已补齐）。
    合并态插件在「默认值 ∪ 已存值」上归一，保证摘要、能力预检与实例一致。
    """
    base = _module_config_defaults(module_id)
    if _uses_effective_config(module_id):
        merged = dict(base)
        merged.update({k: v for k, v in config.items() if k in base})
        eff = _normalize_effective_config(module_id, merged)
    else:
        eff = _normalize_module_config(module_id, dict(config))
    merged = dict(base)
    if isinstance(eff, dict):
        merged.update({k: eff[k] for k in base if k in eff})
    return merged


def _step_name(step_id: str) -> str:
    if step_id in BUILTIN_STEPS:
        return BUILTIN_STEPS[step_id].NAME
    return get_module_info(step_id)["name"]


def _step_display_name(step_id: str) -> str:
    """通知里用的步骤名：取不到就退回标识，不允许因取名失败拖垮收尾。"""
    try:
        return _step_name(step_id)
    except Exception:  # noqa: BLE001 —— 通知文案是尽力而为，不是业务判据
        return step_id


# 步骤主动收停、需要玩家动手时，按步骤结局给标题与正文（文案不共用一条笼统的
# 「进入大厅失败」：重试能解决的和重试解决不了的，动作完全不同）。
_NEEDS_ACTION_COPY = {
    "needs_update": (
        "需要更新游戏",
        "「{name}」发现游戏需要更新：启动器已打开，更新完成后重新运行",
    ),
    "launcher_update": (
        "启动器需要更新",
        "「{name}」检测到启动器自身版本过旧，补丁清单不可能产出。"
        "启动器已打开：请点右下角「启动器更新」，按向导装完后再运行",
    ),
}


# 失败也分两种：撞时限与「画面冻住/进程消失」的诊断完全不同，笼统一条
# 「运行失败」会让玩家按错方向排查（重跑一次往往解决不了后者）。
_FAILED_COPY = {
    "stalled": (
        "启动没有进展",
        "「{name}」画面长时间没有变化、也没识别到任何已知页面，已停止："
        "可能停在未识别的弹窗、对局中，或客户端假死",
    ),
    "window_closed": (
        "游戏意外关闭",
        "「{name}」流程中游戏进程消失了。这次不是更新后的计划内重启，"
        "可能是崩溃、被手动关闭或被其他程序结束",
    ),
}


def _round_ended_payload(results: dict[str, str], needs_action: str | None = None,
                         needs_action_outcome: str | None = None,
                         failed_outcome: str | None = None) -> dict:
    """把本轮结局归约为壳侧可直接展示的通知文案（失败 > 需人工 > 停止 > 完成）。

    「需人工」在队列里记「已停止」，但它不是用户本轮点停止——玩家可能早就忘了
    自己关过自动更新，这条必须提示；只有用户主动按停止（stopped 且无 needs_action）
    才不弹。`needs_action_outcome` 是步骤自己的结局名，决定提示的是哪一件事
    （更新游戏 / 更新启动器）；`failed_outcome` 同理，区分「卡住」与「被关掉」。
    """
    failed = next((sid for sid, state in results.items() if state == "fail"), None)
    if failed is not None:
        name = _step_display_name(failed)
        title, body = _FAILED_COPY.get(
            failed_outcome or "", ("运行失败", "「{name}」执行失败"))
        return {"outcome": "failed", "step": failed,
                "title": title, "body": body.format(name=name)}
    if needs_action is not None:
        name = _step_display_name(needs_action)
        title, body = _NEEDS_ACTION_COPY.get(
            needs_action_outcome or "",
            ("需要人工处理", "「{name}」需要人工处理后再运行"))
        return {"outcome": "needs_action", "step": needs_action,
                "title": title, "body": body.format(name=name)}
    stopped = next((sid for sid, state in results.items() if state == "stopped"), None)
    if stopped is not None:
        name = _step_display_name(stopped)
        return {"outcome": "stopped", "step": stopped,
                "title": "已停止", "body": f"「{name}」已停止"}
    return {"outcome": "completed", "step": None,
            "title": "运行完成", "body": "本轮任务已完成"}


class _StdoutGuard:
    """把一切误写 stdout 的输出（第三方库 print 等）转移到 stderr，保证协议通道纯净。"""

    def write(self, s: str) -> None:
        _STDERR.write(s)
        _STDERR.flush()

    def flush(self) -> None:
        _STDERR.flush()


# ---------- RPC 信任边界 ----------
# 前端可调方法白名单。_dispatch 只查本表，不做属性反射——WebView 内任意 JS
# 不得触达服务对象的其余成员（含 shutdown 之外的全部内部方法与未来新增成员）。
# 新增 RPC 必须同时改三处：本表、SidecarService 方法、前端与 C# 侧常量表
# （apps/MaaRacingMaster.Shell/RpcBridge.cs AllowedMethods）。
HANDLERS = frozenset({
    # 生命周期与模块
    "get_initial_state", "set_run_queue", "set_start_from", "get_status",
    "start", "stop", "close", "shutdown",
    # 首次引导（声明 / 过渡页 / 步骤完成）
    "get_onboarding", "onboarding_event",
    # 升级准备冻结（壳宿主经管道直调，前端不可调；测试 SHELL_ONLY 锁定）
    "prepare_update", "cancel_update_freeze",
    # 模块配置
    "get_module_config", "set_module_config",
    # 外部资源与下载引导
    "open_vigembus_download", "open_external_url", "open_user_data_folder",
    # 插件自有资产安装（core 只按 manifest 声明加载，前端不传 URL/路径）
    "install_asset_start", "install_asset_cancel", "install_asset_status",
    "install_asset_remove",
    # 用户数据目录占用（设置页「调试文件夹」面板）
    "get_data_usage",
    # 注册表优化建议
    "get_registry_optimizations", "set_optimization_prompt_ignored",
    "set_registry_optimization",
    # 可选依赖就绪状态（环境中心「可选依赖」tab）
    "get_optional_dependencies",
    # 更新与公告
    "check_update", "fetch_announcement",
    # 观测
    "fetch_logs", "get_module_dashboard", "get_debug_state",
    # 成就
    "get_achievements", "set_achievement_notify", "note_ui_event",
    "export_achievements", "import_achievements", "reset_achievements",
    # 调试与显示开关
    "set_debug_mode", "set_file_logging", "set_peep", "get_peep_frame",
    # 行为开关
    "set_emergency_stop", "set_click_mode", "set_intent_mode",
    "set_mute_game", "pick_game_exe",
    "set_boost_priority",
})

# 在途请求并发上限：stdin reader 永不阻塞是协议铁律，超限直接拒（前端按
# 普通错误处理并下轮重试），不排队——排队会让 reader 等锁、违背同一铁律。
_MAX_INFLIGHT = 16

# 资产安装中的阶段：与升级冻结、游戏 worker 同层竞争，不能只靠前端置灰
_INSTALL_ACTIVE_PHASES = frozenset({"downloading", "verifying", "extracting", "committing"})


def _install_module_id(params) -> str:
    """从 RPC 参数取模块 id；非 dict / 非字符串一律视为空（宿主不猜）。"""
    raw = params.get("module_id") if isinstance(params, dict) else None
    return raw if isinstance(raw, str) and raw else ""


def _install_status_dict(status) -> dict:
    """安装器状态快照 → RPC 安全字典（前端只消费字段，不执行动作）。

    只收模块无关的公共字段；插件私有的版本/摘要键不进宿主契约，避免宿主
    认识某个模块的资产语义。
    """
    return {
        "task_id": status.task_id,
        "phase": status.phase,
        "revision": status.revision,
        "downloaded": status.downloaded,
        "total": status.total,
        "source": status.source,
        "error": status.error,
    }


def _install_visible_if(module_id) -> dict | None:
    """插件声明的安装入口显隐条件；非法声明按常显处理（不让入口诡异地消失）。"""
    raw = plugin_declared_value(module_id, "ASSET_INSTALLER_VISIBLE_IF")
    if raw is None:
        return None
    cond, _problem = normalize_condition(raw)
    return cond


# ---------- 成就：核心 UI 事实 ----------
# 前端只报原始事件，时间窗判定在这里做。安全口径：UI 事实由前端上报，不保证
# 不可伪造；成就无实物奖励，接受该风险。
CORE_UI_EVENTS = frozenset({"start_click", "start_cancel"})
CORE_UI_REPEAT_WINDOW_S = 60.0
# 本侧会发射的全部事实种别；与 core 成就目录的 rule.fact 双向一致由回归锁守住
# （tests/test_achievement_core_catalog.py）——拼错一个字符就会静默永不触发。
CORE_UI_FACTS = frozenset({
    "core.ui.start_click",
    "core.ui.start_cancel",
    "core.ui.start_repeat_fast",
    "core.ui.cancel_repeat_fast",
})
_UI_EVENT_WARN_INTERVAL_S = 60.0
_ui_event_warn_ts = 0.0


def core_ui_facts(event: str, prev_ts: float | None, now: float) -> list[str]:
    """把一次 UI 事件翻译成要上报的事实种别（纯函数，边界由测试锁死）。

    prev_ts 是该事件上一次到达的时刻（monotonic），None = 本进程内第一次。事实名
    不携带窗口数值：窗口是常量，写进名字等于把可调参数焊进成就 ID。
    """
    if event not in CORE_UI_EVENTS:
        return []
    facts = [f"core.ui.{event}"]
    if prev_ts is not None and (now - prev_ts) < CORE_UI_REPEAT_WINDOW_S:
        facts.append("core.ui.start_repeat_fast" if event == "start_click"
                     else "core.ui.cancel_repeat_fast")
    return facts


def _warn_unknown_ui_event(event: Any) -> None:
    """未知 UI 事件限频告警：前端字面量拼错时，这是日志里唯一的痕迹。"""
    global _ui_event_warn_ts
    now = time.monotonic()
    if now - _ui_event_warn_ts >= _UI_EVENT_WARN_INTERVAL_S:
        logger.log(f"[sidecar] 未知 UI 事件，已忽略: {event!r}", "WARNING")
        _ui_event_warn_ts = now


def _file_dialog(title: str, filter_str: str, default_ext: str, *,
                 save: bool, initial_name: str = "") -> str:
    """弹系统文件对话框，返回所选路径；取消返回空串。

    在 sidecar 侧弹窗：对话框属于本进程自己的 UI，不需要给 WebView 开放任何文件系统
    能力（前端只说"用户点了浏览"，拿不到任意路径读写权）。
    """
    import ctypes
    import ctypes.wintypes as wt

    class OPENFILENAMEW(ctypes.Structure):
        _fields_ = [
            ("lStructSize", wt.DWORD), ("hwndOwner", wt.HWND), ("hInstance", wt.HINSTANCE),
            ("lpstrFilter", wt.LPCWSTR), ("lpstrCustomFilter", wt.LPWSTR),
            ("nMaxCustFilter", wt.DWORD), ("nFilterIndex", wt.DWORD),
            ("lpstrFile", wt.LPWSTR), ("nMaxFile", wt.DWORD),
            ("lpstrFileTitle", wt.LPWSTR), ("nMaxFileTitle", wt.DWORD),
            ("lpstrInitialDir", wt.LPCWSTR), ("lpstrTitle", wt.LPCWSTR),
            ("Flags", wt.DWORD), ("nFileOffset", wt.WORD), ("nFileExtension", wt.WORD),
            ("lpstrDefExt", wt.LPCWSTR), ("lCustData", wt.LPARAM), ("lpfnHook", wt.LPVOID),
            ("lpTemplateName", wt.LPCWSTR), ("pvReserved", wt.LPVOID),
            ("dwReserved", wt.DWORD), ("FlagsEx", wt.DWORD),
        ]

    OFN_OVERWRITEPROMPT = 0x00000002
    OFN_HIDEREADONLY = 0x00000004
    OFN_NOCHANGEDIR = 0x00000008
    OFN_PATHMUSTEXIST = 0x00000800
    OFN_FILEMUSTEXIST = 0x00001000
    OFN_EXPLORER = 0x00080000

    flags = OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_EXPLORER
    flags |= OFN_OVERWRITEPROMPT | OFN_HIDEREADONLY if save else OFN_FILEMUSTEXIST

    buf = ctypes.create_unicode_buffer(initial_name, 2048)
    ofn = OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
    ofn.lpstrFilter = filter_str
    ofn.lpstrFile = ctypes.cast(buf, wt.LPWSTR)
    ofn.nMaxFile = len(buf)
    ofn.lpstrTitle = title
    ofn.lpstrDefExt = default_ext
    ofn.Flags = flags
    comdlg32 = ctypes.WinDLL("comdlg32")
    ok = (comdlg32.GetSaveFileNameW if save else comdlg32.GetOpenFileNameW)(ctypes.byref(ofn))
    return buf.value if ok else ""


def _pick_exe_dialog(title: str = "选择游戏主程序") -> str:
    return _file_dialog(title, "可执行文件 (*.exe)\0*.exe\0所有文件 (*.*)\0*.*\0\0",
                        "exe", save=False)


_JSON_FILTER = "成就备份 (*.json)\0*.json\0所有文件 (*.*)\0*.*\0\0"


def _pick_achievement_export_path(default_name: str) -> str:
    return _file_dialog("导出成就备份", _JSON_FILTER, "json",
                        save=True, initial_name=default_name)


def _pick_achievement_import_path(default_name: str = "") -> str:
    return _file_dialog("选择成就备份", _JSON_FILTER, "json",
                        save=False, initial_name=default_name)


class SidecarService:
    """业务 dispatch 层：线程安全（复用 bridge.py 的 _lock/_worker 语义）。"""

    # 关闭时等模块 worker 收摊的上限（与 logger 的伴随写手排空同阶）。无上限 join
    # 会把「关不掉的 worker」放大成「关不掉的进程」——超时照常收尾，由 incomplete
    # 组与降级分项计数留痕。
    WORKER_JOIN_TIMEOUT_S = 2.0

    # 升级准备冻结的类级默认：跳过 __init__ 构造的测试桩（object.__new__）与任何
    # 未显式初始化的形态都读到「未冻结」——冻结位缺省必须安全（不拦任务）。
    _update_freeze = False

    def __init__(self, protocol_stdout):
        self._out = protocol_stdout
        self._out_lock = threading.Lock()
        self._controller = MaaRacingMasterController()
        self._lock = threading.RLock()
        self._worker = None  # 非 None = start slot 已占用（互斥依据，与 bridge.py 一致）
        # 插件声明的资产安装器实例（module_id → installer），按 manifest.ID 懒加载
        self._asset_installers: dict[str, Any] = {}
        # 运行任务列表（数组序 = 执行序）与启用勾选。默认空列表：装好第一次打开时
        # 由用户按首次引导自己挑选任务，profile 有存档则以存档为准。
        # 不硬编码任何模块 id（见文件头说明）；set_run_queue 校验后整体覆写。
        self._queue_order: list[str] = []
        self._queue_enabled: dict[str, bool] = {}
        # 断点起点（模块 id → 阶段名）：**仅内存**，start 时消费即清——断点不跨会话记忆。
        self._start_from: dict[str, str] = {}
        # 运行实况 {index, total, current_module, current_name}（worker 持有期间非 None）与
        # 上一轮各模块结局 {mid: ok|fail|stopped|skip}（None = 本次启动后还没跑完整轮）。
        self._queue_run: dict | None = None
        self._round_result: dict[str, str] | None = None
        self._round_seq = 0  # 本进程内第几轮（调试运行编号后缀）
        self._inflight = threading.Semaphore(_MAX_INFLIGHT)
        # 已告警过的「未声明键」（每会话首次，避免 4Hz 轮询刷屏）
        self._perf_unknown_warned: set[str] = set()
        # 采样停摆：只在进入/退出时各报一次，不按轮询刷屏
        self._perf_stalled = False
        self._last_log_seq = 0   # 日志增量游标：单调序列号（见 Logger.get_lines_since）
        # 远程数据里**已校验通过**的可打开地址（公告详情）：前端只按逻辑目标名
        # 请求打开，地址留在本进程，不经过 RPC 往返（信任边界见 remote_meta 模块头）。
        self._remote_urls: dict[str, str] = {}
        self._closed = False
        # 升级准备冻结：prepare_update 原子置位，start 据此拒绝新任务。
        # 进程内状态，不持久化——宿主提交失败时由宿主解冻；宿主中途崩溃则随
        # 进程消亡，下个会话自然是未冻结状态（已关闭后的恢复行为）。
        self._update_freeze = False
        # 模块配置缓存：**按模块 id 分槽**，切走的模块配置留在自己的槽里不被覆盖。
        # 槽里只放纯配置数据，**绝不放模块实例**——实例持有线程/文件句柄等资源，
        # 缓存若持有实例，等于把"已经切走的模块"留在内存里继续活着。
        self._module_config_cache: dict[str, dict] = {}
        # 配置修订号：每次 set 成功 +1，前端据此丢弃过期的轮询响应（进程内，不落盘）。
        self._module_config_rev: dict[str, int] = {}
        # 配置派生问题的日志去重：同一模块的同一种问题只记一次（轮询不刷屏）。
        self._config_meta_notes: dict[tuple[str, str], str] = {}
        # 性能优先开关的进程内状态（sidecar 自有，不经 controller；_restore_profile 回放）
        self._boost_priority_enabled = False
        self._achievement_notify = True
        # UI 事件时间戳（按事件名分开记，monotonic）与它们的锁：只服务核心成就的
        # 时间窗判定，不参与业务锁，避免对话框/运行链路互相阻塞。
        self._achievement_ui_last: dict[str, float] = {}
        self._achievement_ui_lock = threading.Lock()
        # 启动即回填上次会话的用户偏好（模块配置缓存 + 调试开关 + 成就通知开关）。
        self._restore_profile()
        # 成就机制：引擎由 sidecar 持有生命周期（registry 只产无运行态声明索引）。偏好已
        # 回填，构造期元成就解锁回调即遵守用户设置；初始化失败降级为成就功能不可用，不阻断启动。
        try:
            # core 自带成就目录先入声明索引，引擎构造时才能读到（失败只降级，不阻断启动）。
            achievement.register_core_catalog()
            self._achievement_engine = achievement.AchievementEngine(
                on_unlock=self._on_achievement_unlock)
            achievement.bind_engine(self._achievement_engine)
        except Exception as exc:  # noqa: BLE001 —— 成就旁路，不拖垮业务后端启动
            self._achievement_engine = None
            achievement.bind_engine(None)
            logger.log(f"[sidecar] 成就引擎初始化失败，成就功能暂不可用: {exc!r}", "WARNING")

    # ---------- 协议输出 ----------

    def send(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False)
        with self._out_lock:
            self._out.write(line + "\n")
            self._out.flush()

    def _send_event_best_effort(self, obj: dict) -> None:
        """尽力发送壳侧事件：管道断开只记日志，绝不上抛。

        保护范围**只包住写这一句**：收尾里的结局归约、采样器注销、线程槽归零
        若自身出错，仍应照常抛出，不能被这里吞掉。
        """
        try:
            self.send(obj)
        except Exception as exc:  # noqa: BLE001 —— 壳已断开时写管道必然失败
            logger.log(f"[sidecar] 事件发送失败（已忽略）: {exc!r}", "WARNING")

    def _respond(self, rid, ok: bool, data=None, error=None) -> None:
        self.send({"type": "response", "id": rid, "ok": ok, "data": data, "error": error})

    # ---------- dispatch ----------

    def run(self) -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                print(f"[sidecar] malformed stdin line ignored: {line!r}", file=sys.stderr)
                continue
            rid = req.get("id")
            method = req.get("method")
            params = req.get("params") or {}
            # 每个 request 独立 handler 线程：stdin reader 永不阻塞。
            # 非 daemon：stdin EOF 后仍等所有在途请求写完响应再退出（shutdown 响应不能丢）。
            if not self._inflight.acquire(blocking=False):
                self._respond(rid, False, None, "sidecar busy (in-flight limit)")
                continue
            threading.Thread(
                target=self._dispatch, args=(method, params, rid)
            ).start()

    def _dispatch(self, method, params, rid) -> None:
        is_shutdown = method == "shutdown"
        try:
            # 白名单查表，不做属性反射：非表内方法名（含任何下划线/内部成员）
            # 一律 unknown，WebView 侧无法触达服务对象的其余接口。
            handler = getattr(self, method, None) if method in HANDLERS else None
            if handler is None:
                self._respond(rid, False, None, f"unknown method {method}")
                return
            ok, data, error = handler(params)
            self._respond(rid, ok, data, error)
        except Exception as exc:  # noqa: BLE001 —— 任何异常如实回给 shell
            logger.log(f"sidecar dispatch 异常: {exc}", "ERROR")
            self._respond(rid, False, None, repr(exc))
        finally:
            self._inflight.release()
            if is_shutdown:
                os._exit(0)  # 响应已发出，立即退出（worker 线程中 sys.exit 无效）

    # ---------- 业务方法（返回 (ok, data, error)） ----------

    def _restore_profile(self) -> None:
        """启动回填上次会话偏好：只取本程序认识的键，未知/非法内容一律忽略。

        - module_config → 按模块分槽回填 _module_config_cache（下次 start 注入新实例）；
        - debug 段 → 直接恢复 controller 的调试开关状态（peep 是会话内开关，不持久化）。
        """
        data = _load_profile()
        if not data:
            return
        # 1) 调试开关（容错：仅按 bool 值恢复，其它类型忽略）
        dbg = data.get("debug")
        if isinstance(dbg, dict):
            dm = dbg.get("debug_mode")
            if isinstance(dm, bool):
                self._controller.set_debug_mode(dm)
            cm = dbg.get("click_mode")
            if isinstance(cm, str):
                if cm == "gamepad":
                    cm = "bg_winpos"
                    logger.log("历史点击方式 gamepad 已下线，自动迁移为 bg_winpos")
                try:
                    self._controller.set_click_mode(cm)
                except ValueError:
                    pass  # 非法值忽略，保持默认
            im = dbg.get("intent_mode")
            if isinstance(im, bool):
                self._controller.set_intent_mode(im)
            mg = dbg.get("mute_game")
            if isinstance(mg, bool):
                self._controller.set_mute_game(mg)
            bp = dbg.get("boost_priority")
            if isinstance(bp, bool):
                # 性能优先：sidecar 进程级开关，重放=按开关方向重新应用（值来自
                # profile，不回写落盘）；不真改 controller，状态自持
                applied = (process_priority.apply_boost() if bp
                           else process_priority.revert())
                self._boost_priority_enabled = bp
                logger.log(f"性能优先({'提级' if bp else '恢复'}): "
                           f"{process_priority.describe(applied)}", "DEBUG")
            an = dbg.get("achievement_notify")
            if isinstance(an, bool):
                self._achievement_notify = an
        # 2) 模块配置 → 按模块分槽回填；键白名单由各模块的 DEFAULT_MODULE_CONFIG 声明
        slots: dict[str, dict] = {}
        for mid, flat in _parse_module_config_slots(data.get("module_config")).items():
            # 未注册（模块已被剥离）或已过有效期的模块不收：留下的槽没有生效路径。
            # 内置步骤没有有效期概念，只要 id 在册就收。
            if mid not in _step_ids() or (mid in MODULE_REGISTRY and module_expired(mid)):
                continue
            flat = _normalize_module_config(mid, flat)
            allowed = _module_config_defaults(mid)
            if _uses_effective_config(mid):
                merged = dict(allowed)
                merged.update({k: flat[k] for k in allowed if k in flat})
                eff = _normalize_effective_config(mid, merged)
                # 旧存档同样只保留原有键：回填不补默认值，否则一次启动就会把
                # 稀疏补丁膨胀成整份默认配置，再写盘时污染下一次升级的兼容判断。
                kept = {k: eff[k] for k in allowed if k in flat and k in eff}
            else:
                kept = {k: flat[k] for k in allowed if k in flat}
            if kept:
                slots[mid] = kept
        self._module_config_cache = slots
        # 3) 运行任务列表：存档里有 order（哪怕是空列表）就按存档恢复；没有存档就
        #    保持空列表，由用户自己挑选任务——新装与升级用户同一口径。
        rq = data.get("run_queue")
        if isinstance(rq, dict) and isinstance(rq.get("order"), list):
            seen: set[str] = set()
            cleaned: list[str] = []
            for mid in rq["order"]:
                if isinstance(mid, str) and mid in _step_ids() and mid not in seen:
                    seen.add(mid)
                    cleaned.append(mid)
            self._queue_order = cleaned
            en = rq.get("enabled")
            self._queue_enabled = ({
                k: bool(v) for k, v in en.items()
                if isinstance(k, str) and k in _step_ids()
            } if isinstance(en, dict) else {})
        # 4) 旧「运行结束后」开关迁移（跑一次即清键）
        self._migrate_legacy_shutdown(data.get("debug"))

    def _migrate_legacy_shutdown(self, dbg: object) -> None:
        """把旧的两个开关折成「关闭游戏」步骤，然后清掉旧键。

        - auto_close_game → 队列末尾补一个关闭游戏步骤（已在列表里就不重复加）；
        - auto_exit_mra   → 该步骤打开「关闭后退出本程序」。

        幂等：迁完把两个键从 profile 里删掉，下次启动不再进入本分支。
        """
        if not isinstance(dbg, dict):
            return
        acg = dbg.get("auto_close_game")
        aem = dbg.get("auto_exit_mra")
        if not isinstance(acg, bool) and not isinstance(aem, bool):
            return
        with self._lock:
            if acg is True or aem is True:
                if CloseGameStep.ID not in self._queue_order:
                    self._queue_order.append(CloseGameStep.ID)
                self._queue_enabled[CloseGameStep.ID] = True
            if aem is True:
                slot = dict(self._module_config_cache.get(CloseGameStep.ID) or {})
                slot["exit_app"] = True
                self._module_config_cache[CloseGameStep.ID] = slot
            snapshot = self._queue_snapshot()
            cfg_snapshot = {mid: dict(cfg) for mid, cfg in self._module_config_cache.items() if cfg}
        migrated = []
        if acg is True:
            migrated.append("关闭游戏")
        if aem is True:
            migrated.append("关闭后退出本程序")
        dbg.pop("auto_close_game", None)
        dbg.pop("auto_exit_mra", None)
        _save_profile({
            "debug": dbg,
            "run_queue": snapshot,
            "module_config": cfg_snapshot,
        })
        logger.log(
            "旧「运行结束后」开关已迁移到任务列表: " + ("、".join(migrated) if migrated else "（原本都关着）")
        )

    def _onboarding_state(self) -> dict:
        """读取并规范化 onboarding 段：无效步骤 id 丢弃，缺字段补空值。"""
        raw = _load_profile().get("onboarding")
        state = raw if isinstance(raw, dict) else {}
        done = state.get("steps_done")
        if not isinstance(done, list):
            done = []
        done = [s for s in done if isinstance(s, str) and s in _ONBOARDING_STEPS]
        return {
            "terms_version": state.get("terms_version") or "",
            "terms_accepted_at": state.get("terms_accepted_at"),
            "launch_seen_at": state.get("launch_seen_at"),
            "steps_done": done,
            "finished_at": state.get("finished_at"),
            # None = 还没判过（首次同意时补记）；老用户升级当天才写得进来
            "existing_user": state.get("existing_user"),
        }

    def _is_existing_user(self) -> bool:
        """升级上来的老用户：只补声明、不补引导。

        判定口径见 _legacy_user_from_profile：写进 onboarding 段的既有结论优先，
        段里没有结论时按「有业务数据、没有引导记录」判为老用户。
        """
        return _legacy_user_from_profile(_load_profile())

    def get_onboarding(self, params):
        """首次引导状态：声明、过渡页、步骤完成集合与完成时间。"""
        state = self._onboarding_state()
        version = state["terms_version"]
        return (True, {
            "terms_version": _ONBOARDING_TERMS_VERSION,
            # 文案版本不一致 = 声明改过，需要重新同意
            "terms_accepted": version == _ONBOARDING_TERMS_VERSION and bool(state["terms_accepted_at"]),
            "terms_accepted_at": state["terms_accepted_at"],
            "launch_seen": bool(state["launch_seen_at"]),
            "steps_done": state["steps_done"],
            "finished_at": state["finished_at"],
            "existing_user": self._is_existing_user(),
            "steps": list(_ONBOARDING_STEPS),
        }, None)

    def onboarding_event(self, params):
        """逐事件写入引导状态：每次变更立即落盘，强杀后最多丢一个事件。

        事件幂等：重复的 step_done / finish 不会产生重复数据；未知事件与未知
        步骤 id 一律拒绝，前端拼错时能立刻看见。读改写整体串行，两笔并发事件
        不会互相覆盖（各自读到的都是上一笔的结果）。
        """
        kind = params.get("type")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with _ONBOARDING_LOCK:
            state = self._onboarding_state()
            if kind == "accept_terms":
                state["terms_version"] = _ONBOARDING_TERMS_VERSION
                state["terms_accepted_at"] = now
                # 身份在同意这一刻固定：之后再读 profile 已经多出 onboarding 段，
                # 按段判会把老用户误判成新用户
                if state.get("existing_user") is None:
                    state["existing_user"] = self._is_existing_user()
            elif kind == "seen_launch":
                state["launch_seen_at"] = state["launch_seen_at"] or now
            elif kind == "step_done":
                sid = params.get("id")
                if sid not in _ONBOARDING_STEPS:
                    return (False, None, f"未知引导步骤: {sid}")
                if sid not in state["steps_done"]:
                    state["steps_done"].append(sid)
            elif kind == "finish":
                # 幂等：重复 finish 不改写首次完成时间
                state["finished_at"] = state["finished_at"] or now
            else:
                return (False, None, f"未知引导事件: {kind}")
            if not _save_profile({"onboarding": state}):
                return (False, None, "引导状态保存失败，请重试")
            return (True, state, None)

    def get_initial_state(self, params):
        return (True, {
            # 显示串：源码模式带「+领先次数（源码模式）」，打包模式为包内固化快照；
            # 版本比较另用 _version_tuple()（内部仍取干净基线，不受此后缀影响）
            "version": __display_version__,
            "modules": self._module_list(),
            # 通用默认封面：前端在「模块无专属封面 / 封面加载失败」时回落到它，
            # 由核心解析成 URL 下发（前端不认识插件目录结构）
            "cover_default": default_cover_url(),
            "queue": self._queue_snapshot(),
            # 断点起点（仅内存，不落盘）：GUI 展示「从此处开始」用
            "breakpoints": dict(self._start_from),
            "module_assets": self._module_assets_map(),
            "model_ok": self._enabled_assets_ok(),
            "is_running": self._controller.execution_active,
            "module_active": self._controller.module_active,
        }, None)

    def _module_list(self) -> list:
        """GUI 任务卡与模块管理弹窗的数据源：内置步骤 + 活动模块。

        kind 字段供前端区分（步骤没有阶段与有效期），其余字段同构——前端渲染同一套卡片。
        has_dashboard 标识模块是否有数据看板；步骤不参与看板中心，恒 False。
        """
        items = [
            {
                "id": sid,
                "name": cls.NAME,
                "stages": [],
                "kind": "builtin",
                "requires_gamepad_exclusive": False,
                "expired": False,
                "valid_until": None,
                # 步骤只跑一次，没有数据看板
                "has_dashboard": False,
                # 封面 URL 由核心解析（None = 未声明/文件缺失，前端回落 cover_default）
                "cover": cover_url_for(sid),
                # 默认配置随列表下发：前端「重置」要填回的就是这一份，不在前端另存
                "config_defaults": dict(cls.DEFAULT_CONFIG),
            }
            for sid, cls in BUILTIN_STEPS.items()
        ]
        for mid in MODULE_REGISTRY:
            info = get_module_info(mid)
            items.append({
                "id": mid,
                "name": info["name"],
                "stages": info["stages"],
                "kind": "module",
                "requires_gamepad_exclusive": info["requires_gamepad_exclusive"],
                "expired": info["expired"],
                "valid_until": info["valid_until"],
                # 看板资格由模块类声明，核心只下发标志（渲染组件在前端）
                "has_dashboard": info["has_dashboard"],
                # 封面 URL 由核心解析（None = 未声明/文件缺失，前端回落 cover_default）
                "cover": cover_url_for(mid),
            })
        return items

    def _queue_snapshot(self) -> dict:
        with self._lock:
            return {"order": list(self._queue_order), "enabled": dict(self._queue_enabled)}

    def _enabled_ids(self) -> list[str]:
        """启用勾选的模块 id，按列表顺序（= 执行顺序）。"""
        with self._lock:
            return [mid for mid in self._queue_order if self._queue_enabled.get(mid)]

    def _module_assets_map(self) -> dict:
        """任务列表内各模块的插件资源齐备状态（REQUIRED_ASSETS 缺失检测，几个 stat 调用）。"""
        out = {}
        for mid in self._queue_order:
            try:
                out[mid] = not check_required_assets(mid)
            except KeyError:
                out[mid] = True  # 模块已剥离/未注册：不告警，由启动校验兜底
        return out

    def _enabled_assets_ok(self) -> bool:
        """启用模块的插件资源是否全部齐备（状态栏「插件资源缺失」提示的数据源）。"""
        return all(self._module_assets_map().get(mid, True) for mid in self._enabled_ids())

    def set_run_queue(self, params):
        """覆写运行任务列表（数组序 = 执行序）与启用勾选，落盘持久化。

        - **运行中一律拒绝**：队列是本次运行的编排依据，运行中改会让「排队中」
          卡片与实况对不上；
        - order 必须是已知模块 id 的列表（未知 id 拒绝而非静默丢弃——前端传错要让它
          看得见）；enabled 只收已知 id 的布尔值；
        - 已过有效期的模块须带 force=true（GUI 弹窗确认后下发），否则拒绝。
        """
        order = params.get("order")
        enabled = params.get("enabled")
        if not isinstance(order, list) or not all(isinstance(m, str) for m in order):
            return (False, None, "order 必须为模块 id 字符串列表")
        known = _step_ids()
        unknown = [m for m in order if m not in known]
        if unknown:
            return (False, None, f"模块不存在: {', '.join(unknown)}")
        if len(set(order)) != len(order):
            return (False, None, "order 中存在重复模块")
        if not isinstance(enabled, dict) or not all(isinstance(k, str) for k in enabled):
            return (False, None, "enabled 必须为「模块 id → 是否启用」映射")
        unknown_en = [k for k in enabled if k not in known]
        if unknown_en:
            return (False, None, f"模块不存在: {', '.join(unknown_en)}")
        # 启用且在列表里的过期模块须确认（force）；仅存在于列表但未勾选的不拦——
        # 不跑的模块没有「使用」发生
        force = bool(params.get("force"))
        expired_on = [
            m for m in order
            if enabled.get(m) and m in MODULE_REGISTRY and module_expired(m)
        ]
        if expired_on and not force:
            return (False, None, f"模块已过期，需确认后才能加入: {', '.join(expired_on)}")
        with self._lock:
            # 检查与写入同一临界区：校验间隙里 start 可能已受理 worker
            if self._worker is not None:
                return (False, None, "运行中不允许修改任务列表，请先停止")
            prev_order, prev_enabled = self._queue_order, self._queue_enabled
            self._queue_order = list(order)
            # 启用位收敛为「只挂在列表内的模块」：移出列表的模块连带清掉启用位，
            # profile 里不残留悬空键（再入列时由前端显式给值）
            self._queue_enabled = {k: bool(v) for k, v in enabled.items() if k in self._queue_order}
            snapshot = self._queue_snapshot()
            # 落盘与更新同锁：写盘顺序必须等于内存更新顺序，否则并发两笔可能
            # 按相反顺序落盘，重启恢复到旧配置
            if not _save_profile({"run_queue": snapshot}):
                # 落盘失败不能留「内存已改、磁盘没改」的错位：回滚内存再报错
                self._queue_order, self._queue_enabled = prev_order, prev_enabled
                return (False, None, "任务列表保存失败，请重试")
        # 回显只写文件、不上面板（面板降噪）：GUI 勾选态本身就是操作提示，回显冗余。
        logger.log(f"运行任务列表已更新: 启用 {self._enabled_ids() or '无'}", "DEBUG")
        return (True, snapshot, None)

    def set_start_from(self, params):
        """设置某模块的断点起点（仅内存，start 消费即清，不跨会话记忆）。

        stage 传 None/缺省 = 清除断点（回到从头跑）。运行中拒绝：断点属「下一次
        启动」的编排，运行中的轮次已经成型。
        """
        module_id = params.get("module_id")
        if module_id in BUILTIN_STEPS:
            return (False, None, "内置步骤没有细分阶段，不能设断点")
        if module_id not in MODULE_REGISTRY:
            return (False, None, f"模块不存在: {module_id}")
        stage = params.get("stage")
        if stage is not None:
            try:
                stages = get_module_info(module_id)["stages"]
            except KeyError:
                return (False, None, f"模块不存在: {module_id}")
            if stage not in stages:
                return (False, None, f"断点 {stage} 不属于模块 {module_id} 的阶段")
        with self._lock:
            # 检查与写入同一临界区：校验间隙里 start 可能已受理 worker
            if self._worker is not None:
                return (False, None, "运行中不允许设置断点，请先停止")
            if stage is None:
                self._start_from.pop(module_id, None)
            else:
                self._start_from[module_id] = stage
            breakpoints = dict(self._start_from)
        if stage:
            logger.log(f"断点模式: {module_id} 将从「{stage}」开始运行")
        return (True, {"breakpoints": breakpoints}, None)

    def get_status(self, params):
        with self._lock:
            worker = self._worker
            queue_run = dict(self._queue_run) if self._queue_run else None
            round_result = dict(self._round_result) if self._round_result is not None else None
        # 性能载荷**只读采样器快照**，不再直接问模块：面板看到的和 perf.jsonl
        # 记下的是同一份数据（采样器是唯一采集时钟与唯一写手）。代价是数字最多
        # 滞后一个采样周期（1s），换的是「看到的＝记下的」。
        snap = perf_sampler.snapshot()
        self._check_sampler_stall(snap)
        perf = build_perf_payload(snap.get("domain"), snap)
        dbg = self._controller.debug.status()
        worker_active = worker is not None and worker.is_alive()
        execution_active = self._controller.execution_active
        # 停止请求已置位、且执行体或 worker 线程仍在收尾：供界面在收尾期间明确显示「停止中」，
        # 不必再从「运行项名还在不在」反推（运行项名要到最后才清，反推会让停止中分支永远走不到）。
        stopping = bool(self._controller.manual_stop_requested
                        and (worker_active or execution_active))
        return (True, {
            # 执行活跃：模块与内置步骤共用同一把“运行中”判据（前后端锁定/高亮同源）
            "is_running": execution_active,
            "module_active": self._controller.module_active,
            "current_stage": self._controller.current_stage,
            "current_module": self._controller.current_module_id,
            "worker_active": worker_active,
            "stopping": stopping,
            # 运行实况：第几个/共几个、正在跑哪个模块（前端据此点亮对应任务卡）
            "queue_run": queue_run,
            # 运行身份：日志/调试/流水/性能共用（空闲时为 None）
            "run_id": logger.current_run_id,
            # 上一轮各模块结局（ok|fail|stopped|skip；None = 启动后尚未跑完整轮）
            "round_result": round_result,
            # 调试流归属（执行器与导航图当前节点）：供排障读取，不进状态行——
            # 状态行的「当前」只取阶段名或运行项名，节点名是内部细节（见 js/status-label.js）
            "debug_owner": dbg.get("owner"),
            "debug_label": dbg.get("label"),
            "debug_stage": dbg.get("stage"),
            "debug_seq": dbg.get("seq"),
            "peep_state": dbg.get("peep_state"),
            "debug_degraded": bool(dbg.get("degraded")),
            # 资源齐备状态随轮询持续下发（前端闲置态据此维持「插件资源缺失」提示，
            # 并在任务卡上标出具体缺资源的模块）；实现只是几个 stat 调用，4Hz 轮询无压力
            "module_assets": self._module_assets_map(),
            "model_ok": self._enabled_assets_ok(),
            "perf": perf,
        }, None)

    # ---------- 活动模块配置（接口为通用 module_config 路由，配置条目随现役插件）----------

    def _note_config_meta(self, module_id: str, kind: str, message: str) -> None:
        """同一种配置派生问题只记一次：配置视图会被 1s 轮询反复读取，不能刷屏。"""
        key = (module_id, kind)
        with self._lock:
            if self._config_meta_notes.get(key) == message:
                return
            self._config_meta_notes[key] = message
        logger.log(message, "WARNING")

    def _attach_config_meta(self, module_id: str, payload: dict,
                            live: Any = None, rev: int | None = None) -> dict:
        """给配置响应补表单元数据、摘要与（运行中的）状态行。

        静态视图与 live 路径共用。只认通用形状：表单结构、字符串列表、{text,level}；
        业务文案全部由模块自己产出，core 不做解释。``rev`` 由调用方在读取配置的同一
        锁区内取好传入，保证「配置内容与修订号」出自同一时刻。
        """
        cls = MODULE_REGISTRY.get(module_id)
        if rev is None:
            with self._lock:
                rev = self._module_config_rev.get(module_id, 0)
        payload["_rev"] = rev

        # 1) 表单契约：none/ok/partial/invalid/unsupported_version 四态可区分
        ui = normalize_config_ui(cls, set(_module_config_defaults(module_id)))
        payload["_ui_state"] = ui.state
        if ui.schema is not None:
            payload["_ui"] = ui.schema
        else:
            payload.pop("_ui", None)
        if ui.note:
            payload["_ui_note"] = ui.note
        else:
            payload.pop("_ui_note", None)
        if ui.warnings:
            self._note_config_meta(
                module_id, "ui",
                f"[模块配置] {module_id} 配置面板可用性变化：{ui.state}；"
                + "；".join(ui.warnings))

        # 2) 下拉候选：模块静态枚举，不建实例
        choices_fn = getattr(cls, "config_choices", None) if cls is not None else None
        if callable(choices_fn):
            try:
                choices = choices_fn()
            except Exception as exc:  # noqa: BLE001 —— 选项枚举失败不阻断配置读取
                logger.log(f"[模块配置] {module_id} 选项枚举失败: {exc!r}", "WARNING")
                choices = None
            if isinstance(choices, dict) and choices:
                payload["_choices"] = choices
            else:
                payload.pop("_choices", None)
        else:
            payload.pop("_choices", None)

        # 3) 摘要：入参是投影后的有效配置（默认值已合并、旧键已折算、无 _ 元数据）
        summary_fn = getattr(cls, "config_summary", None) if cls is not None else None
        chips: list[str] = []
        if callable(summary_fn):
            eff = _project_config(
                module_id, {k: v for k, v in payload.items() if not k.startswith("_")})
            try:
                raw_summary = summary_fn(eff)
            except Exception as exc:  # noqa: BLE001 —— 摘要失败不阻断配置读取
                self._note_config_meta(
                    module_id, "summary",
                    f"[模块配置] {module_id} 摘要计算失败，已省略: {exc!r}")
            else:
                chips, problem = normalize_summary(raw_summary)
                if problem:
                    self._note_config_meta(
                        module_id, "summary",
                        f"[模块配置] {module_id} 摘要不可用，已省略: {problem}")
        payload["_summary"] = chips

        # 4) 运行状态行：只有活实例能提供；异常与非法形状都只让状态行缺席
        if live is not None:
            status_fn = getattr(live, "config_status", None)
            if callable(status_fn):
                try:
                    raw_status = status_fn()
                except Exception as exc:  # noqa: BLE001 —— 状态失败不影响配置读取
                    self._note_config_meta(
                        module_id, "status",
                        f"[模块配置] {module_id} 运行状态计算失败，已省略: {exc!r}")
                else:
                    status, problem = normalize_status(raw_status)
                    if problem:
                        self._note_config_meta(
                            module_id, "status",
                            f"[模块配置] {module_id} 运行状态不可用，已省略: {problem}")
                    if status is not None:
                        payload["_status"] = status
            if "_status" not in payload:
                payload.pop("_status", None)
        return payload

    def _module_config_view(self, module_id: str) -> dict:
        """某模块的配置视图（未运行时）：模块声明的默认值 ← 该模块自己的缓存槽。

        两条纪律：
          - **不创建实例**——读配置是纯数据操作。模块的 ``get_module_config`` 只在
            "该模块正在运行"时被调用（那份带 `_state` 实况），不再为了读默认值建离线段实例；
          - **槽按模块隔离**——切走的模块配置留在自己的槽里，不被后来者覆盖。

        下拉型配置项的可选值由模块的 ``config_choices()`` 静态枚举（不建实例），
        与表单元数据、摘要一起由 ``_attach_config_meta`` 附加。
        """
        view = _module_config_defaults(module_id)
        with self._lock:
            cached = self._module_config_cache.get(module_id)
            rev = self._module_config_rev.get(module_id, 0)
        if cached:
            view.update(cached)
        if _uses_effective_config(module_id):
            # 合并态插件：表单与摘要读同一份有效配置。稀疏槽本身不展开联动键，
            # 只在这里投影，持久化仍保持提交键集合。
            view = _project_config(module_id, view)
        return self._attach_config_meta(module_id, view, rev=rev)

    def get_module_config(self, params):
        module_id = params.get("module_id")
        if not module_id:
            # 任务列表化之后没有「当前选中模块」可兜底：读谁的配置必须点名
            return (False, None, "缺少 module_id")
        live_id, live = self._controller.active_module_snapshot()
        if live is not None and live_id == module_id:
            # 运行中：实例权威——同 id 的运行实例是唯一知道实况（_state）的地方。
            # 身份取控制器的注册键（不是实例 ID）：历史/外置插件的类属性可能
            # 缺失或与 manifest.ID 不一致，实时读取仍必须落回自己那个配置槽。
            # 修订号在读取实例前取好：之后若有配置写入，本次响应按旧版本被前端丢弃。
            with self._lock:
                rev = self._module_config_rev.get(module_id, 0)
            getter: Any = getattr(live, "get_module_config", None)
            if not callable(getter):
                return (True, {}, None)
            try:
                raw = getter()
            except Exception as exc:  # noqa: BLE001
                return (False, None, f"读模块配置失败: {exc!r}")
            # 契约：模块的 get_module_config() 返回 dict；返回值不符时按空配置处理，
            # 不让一个写错的模块把 GUI 的配置读取整条打断。
            if not isinstance(raw, dict):
                return (True, {}, None)
            raw = dict(raw)  # 别把 _ui/_summary 等元数据写回模块自己的返回对象
            raw.setdefault("module_id", module_id)
            return (True, self._attach_config_meta(module_id, raw, live=live, rev=rev), None)
        # 未运行：默认值 ∪ 缓存（GUI 改过但还没 start 的值）
        view = self._module_config_view(module_id)
        view.setdefault("module_id", module_id)
        return (True, view, None)

    def set_module_config(self, params):
        config = params.get("config") or {}
        module_id = params.get("module_id")
        if not module_id:
            return (False, None, "缺少 module_id，配置无处可存")
        if module_id not in _step_ids():
            return (False, None, f"模块不存在: {module_id}")
        # 只收该模块声明过的键（白名单 = DEFAULT_MODULE_CONFIG / 步骤 DEFAULT_CONFIG 的键集）
        config = _normalize_module_config(module_id, config)
        allowed = _module_config_defaults(module_id)
        effective_mode = _uses_effective_config(module_id)
        try:
            with self._lock:
                target = dict(self._module_config_cache.get(module_id) or {})
                submitted = {k: v for k, v in config.items() if k in allowed}
                target.update(submitted)
                if effective_mode:
                    # 合并态：默认值 ∪ 已存槽 ∪ 本次补丁一起归一，避免单键更新
                    # 只按补丁自身判组合（直行档下打开录制、随后只切档位会复活录制）。
                    merged = dict(allowed)
                    merged.update(target)
                    eff = _normalize_effective_config(module_id, merged)
                    # 只持久化「原有键 / 本次提交键」的归一值：单键提交不应把
                    # 无关的默认值写进存档（存档是稀疏补丁，不是有效配置快照）。
                    keep = set(target) | set(submitted)
                    target = {k: eff[k] for k in allowed if k in keep and k in eff}
                self._module_config_cache[module_id] = target
                self._module_config_rev[module_id] = self._module_config_rev.get(module_id, 0) + 1
                snapshot = {mid: dict(cfg) for mid, cfg in self._module_config_cache.items() if cfg}
                # 写盘持久化（按模块分槽）与更新同锁，保证写盘顺序=内存更新顺序；
                # 下次启动由 _restore_profile 回填；失败仅记警告。
                # **只写缓存、不做运行中热更新**：运行中的模块以实例为准，配置下次「开始」才注入。
                _save_profile({"module_config": snapshot})
        except Exception as exc:  # noqa: BLE001
            return (False, None, f"写模块配置失败: {exc!r}")
        result = self._module_config_view(module_id)
        result.setdefault("module_id", module_id)
        return (True, result, None)

    def start(self, params):
        """快速响应 + worker 线程按队列顺序逐个跑启用的模块。

        启动校验对**每个启用模块**按其本次配置逐个过一遍，任何一个不满足都整批
        拒绝（fail-fast，报错点名模块）——「中止整轮」的失败策略从受理前就开始：
        跑一半才发现手柄没断，前面模块的成果就被浪费了。断点起点在组装计划时
        消费即清（不跨轮记忆，更不跨会话）。
        """
        del params  # 计划完全由任务列表 + 配置槽 + 断点表组成，start 不带参
        with self._lock:
            if self._closed:
                return (False, None, "正在关闭")
            if self._update_freeze:
                return (False, None, "升级准备中，完成或放弃升级后再试")
            if self._worker is not None:  # slot 已占用，不以 is_alive() 判断
                return (False, None, "已在运行")
            if self._install_busy():
                # 与安装入口对称的准入：安装写受管目录时游戏不得并发读/占用权重
                return (False, None, "资产安装进行中，等待安装完成后再启动")
            enabled = self._enabled_ids()
            if not enabled:
                return (False, None, "任务列表没有启用的模块")
            plan: list[dict] = []
            for module_id in enabled:
                # 组装：该模块自己的缓存槽（GUI 先改后 start 的值）。槽按模块 id 取，
                # 不存在"老模块缓存污染新模块"。
                merged_cfg = dict(self._module_config_cache.get(module_id) or {})
                if merged_cfg:
                    self._module_config_cache[module_id] = dict(merged_cfg)
                cfg = merged_cfg or None
                # 内置步骤：没有阶段、断点、插件资源与手柄约束，只按顺序跑一次
                if module_id in BUILTIN_STEPS:
                    plan.append({"kind": "builtin", "id": module_id,
                                 "start_from": None, "config": cfg})
                    continue
                # 断点先读不消费：整批校验通过后才统一消费（任一模块被拒都不吞断点）
                start_from = self._start_from.get(module_id)
                try:
                    stages = get_module_info(module_id)["stages"]
                except KeyError:
                    return (False, None, f"模块不存在: {module_id}")
                if start_from is not None and start_from not in stages:
                    return (False, None, f"断点 {start_from} 不属于模块 {module_id} 的阶段")
                module_cls = MODULE_REGISTRY[module_id]
                # 启动约束按**本次配置**求值：模块可因模式不同放宽。比如某模式的演示录制
                # 不操纵车辆（不创建虚拟设备），而维护者正要用物理手柄驾驶——不能要求
                # 他断开手柄。
                if module_cls.requires_exclusive_gamepad(cfg) and has_physical_controller():
                    return (False, None, f"{module_id}: 请断开所有物理手柄后再运行")
                # 插件自带资源校验（REQUIRED_ASSETS）：缺失时拦截并给出插件内具体路径。
                missing_assets = check_required_assets(module_id)
                if missing_assets:
                    return (False, None, f"{module_id}: 插件资源缺失: " + ", ".join(missing_assets))
                # 依赖虚拟手柄的模块在 ViGEmBus 驱动缺失时提前拦下，返回结构化错误码
                # VIGEM_BUS_MISSING，供前端弹「下载并安装 ViGEmBus 驱动」引导。
                if ("gamepad" in module_cls.required_capabilities(cfg)
                        and not self._controller.gamepad_available()):
                    return (False, None, (
                        f"{module_id}: VIGEM_BUS_MISSING: 检测到缺少 ViGEmBus 驱动，"
                        "无法创建虚拟手柄。请先点击「下载并安装 ViGEmBus 驱动」完成安装后重试。"
                    ))
                plan.append({"kind": "module", "id": module_id,
                             "start_from": start_from, "config": cfg})
            # 计划整体通过校验后统一消费断点（消费即清，不跨轮记忆）
            for item in plan:
                if item["start_from"] is not None:
                    self._start_from.pop(item["id"], None)
            self._round_result = None
            self._queue_run = {"index": 0, "total": len(plan),
                               "current_module": plan[0]["id"],
                               "current_name": _step_display_name(plan[0]["id"])}
            self._round_seq = getattr(self, "_round_seq", 0) + 1
            base = logger.session_token or time.strftime("%Y%m%d_%H%M%S")
            run_id = f"{base}_r{self._round_seq}"
            # 运行身份的唯一生成点：日志/调试/流水/性能/壳事件都消费它
            logger.set_run_id(run_id)
            logger.set_round(self._round_seq)
            # 受理即清停止信号（与 worker 创建同一锁区间）：worker 启动后再清
            # 会吞掉受理与执行之间到达的停止
            self._controller.clear_run_requests()
            worker = threading.Thread(
                target=self._worker_main,
                args=(plan, run_id),
                daemon=True,
                name="module-worker",
            )
            self._worker = worker
            worker.start()
        breakpoints_used = [it["start_from"] for it in plan if it["start_from"]]
        if breakpoints_used:
            logger.log(f"断点模式: 从 {breakpoints_used} 开始运行")
        return (True, None, None)

    def _check_sampler_stall(self, snap: dict) -> None:
        """断档可见：采样线程卡死时，面板会一直显示陈旧数字且毫无异样。

        只能由**外部观察者**（本服务 250ms 轮询线程）发现——卡住的线程喊不出
        「我卡住了」，自己写的告警也发不出去。进入/退出各报一次，不刷屏。
        """
        stalled = bool(snap.get("stalled"))
        if stalled and not self._perf_stalled:
            logger.log(f"[perf] 采样器已 {snap.get('age_s')}s 未更新（采样线程"
                       f"可能卡死），面板数字为陈旧值", "WARNING")
        elif not stalled and self._perf_stalled:
            logger.log("[perf] 采样器恢复更新", "INFO")
        self._perf_stalled = stalled

    # ---------- 性能领域行取值口（注册给采样器） ----------

    def _make_perf_reader(self):
        """构造领域行取值口：闭包内每次取当前活动模块，换模块自动跟随。

        契约要求取值**纯读、常数时间、不抛异常**——异常在这里就地转成
        `read_error` 行，采样线程不会被模块拖住。
        """
        def read() -> list[dict]:
            module = self._controller.active_module
            # 线程标签随模块走：每拍整体替换（9 条 dict 复制，1Hz 可忽略），
            # 换模块自动跟上；线程本身由采样器嗅探，模块只贴标签
            perf_sampler.set_thread_labels(
                getattr(module, "THREAD_LABELS", None) if module else None)
            declared = rows_for(module)
            if not declared:
                return []
            reader = getattr(module, "read_perf_snapshot", None)
            if not callable(reader):
                return all_missing(declared, "not_reported")
            try:
                rows, unknown = normalize(declared, reader())
            except Exception as exc:  # noqa: BLE001 —— 读数失败不拖垮采样线程
                logger.log(f"[sidecar] 性能取值失败: {exc}", "DEBUG")
                return all_missing(declared, "read_error")
            for k in unknown:
                if k not in self._perf_unknown_warned:
                    self._perf_unknown_warned.add(k)
                    logger.log(f"[perf] 模块返回了未声明的键 {k!r}，已丢弃",
                               "WARNING")
            return rows
        return read

    def _worker_main(self, plan: list[dict], run_id: str | None = None) -> None:
        """按计划顺序逐个跑（活动模块 / 内置步骤）；失败或手动停止即中止整轮。

        判定表（每一项结束后）：
          - 抛异常 / 自然完成不成立 → 该项 fail，中止（报错退出）；
          - manual_stop=True → 该项 stopped，中止（用户停止）；
          - 内置步骤发现需要人工（needs_update / launcher_update）→ 该项 stopped，
            中止（非点击收停：轮次结局报 needs_action，壳侧照样发通知，文案按
            步骤结局分开——游戏要更新与启动器要更新是两种动作）；
          - 步骤请求退出本程序（「关闭游戏」里的选项）→ 该项 ok，剩余项 skip；
          - 其余（自然跑完，含模块到限自动停止）→ ok，继续下一个。
        注意不能在启动下一项**之后**才查停止信号——启动入口会清 stop_event，
        事后查永远看不到上一轮的停止；必须在循环里、调启动之前依据上一轮的结局判据
        决定去留。
        """
        results: dict[str, str] = {}
        all_natural = True
        needs_action_step: str | None = None  # 步骤要求人工处理（更新游戏 / 更新启动器）
        needs_action_outcome: str | None = None  # 步骤自己的结局名，决定通知文案
        failed_outcome: str | None = None  # 失败步骤的结局名（stalled / window_closed）
        total = len(plan)
        # 运行边界：清手动停止/退出请求/停止信号，并获取运行级全局性质（静音）
        try:
            self._controller.begin_run()
        except Exception:  # noqa: BLE001 —— 运行级初始化故障不得阻断执行
            pass
        # 运行级调试流：整轮共享一个运行编号；段由各执行器在项内压/弹。
        try:
            self._controller.debug.begin_run(run_id)
        except Exception:  # noqa: BLE001 —— 调试流故障不得阻断运行
            pass
        # 轮次开始放在工作线程内（而非 start 受理接口），与收尾块对称：
        # 受理成功但线程没起来时，壳侧不会空亮。
        self._send_event_best_effort({
            "type": "event", "event": "round_started",
            "data": {"total": total, "first_step": plan[0]["id"] if plan else None,
                     "run_id": run_id, "ts_wall_ns": time.time_ns(),
                     "ts_mono_ns": time.monotonic_ns()},
        })
        # 领域行取值口在整轮期间有效（内部按当前活动模块取值），结束后注销
        perf_sampler.set_domain_reader(self._make_perf_reader())
        try:
            for i, item in enumerate(plan):
                step_id = item["id"]
                # 两项之间按下的停止：下一项不再启动（项入口不会清手动停止）
                if self._controller.manual_stop_requested:
                    results[step_id] = "stopped"
                    all_natural = False
                    break
                with self._lock:
                    self._queue_run = {"index": i, "total": total,
                                       "current_module": step_id,
                                       "current_name": _step_display_name(step_id)}
                try:
                    if item["kind"] == "builtin":
                        self._controller.run_builtin_step(step_id, item.get("config"))
                    else:
                        # 模块配置注入：在 start_module 内部 create_module 之后、module.start() 之前
                        self._controller.start_module(
                            step_id, item.get("start_from"), module_config=item.get("config"))
                except Exception as exc:
                    logger.log(f"运行异常: {exc}", "ERROR")
                    results[step_id] = "fail"
                    all_natural = False
                    break
                # 手动停止先判：步骤被停止时它同样"没跑完"，但那是用户按的停止，
                # 不是失败——顺序反过来会把「已停止」显示成「失败」。
                if self._controller.manual_stop_requested:
                    results[step_id] = "stopped"
                    all_natural = False
                    break
                # 步骤按自己的判据主动收停并等待人工（发现游戏更新 / 启动器过旧，
                # 启动器页面留着）：检查按设计工作，不是失败，也不是手动停止。
                # 同样要先于 last_run_natural 判定，否则会被显示成「失败」。
                step_outcome = self._controller.last_step_outcome
                if (item["kind"] == "builtin"
                        and step_outcome in ("needs_update", "launcher_update")):
                    results[step_id] = "stopped"
                    needs_action_step = step_id
                    needs_action_outcome = step_outcome
                    all_natural = False
                    break
                if not self._controller.last_run_natural:
                    # 内部吞掉的执行异常（已记 ERROR 日志）：自然完成不成立
                    results[step_id] = "fail"
                    if item["kind"] == "builtin":
                        failed_outcome = self._controller.last_step_outcome
                    all_natural = False
                    break
                # 步骤按运行模式主动跳过（如仅显示意图时不进大厅）：日志已经写了
                # 原因，队列里记「已跳过」而不是「已完成」——不能把没验证过的状态
                # 报成已验证。整轮继续跑，与 intent 的既有语义一致。
                if (item["kind"] == "builtin"
                        and self._controller.last_step_outcome == "skipped"):
                    results[step_id] = "skipped"
                else:
                    results[step_id] = "ok"
                if self._controller.exit_requested:
                    # 步骤明确要求退出本程序：后面的项按中止处理，不再执行
                    break
        finally:
            # 中止时剩余未跑的项标记 skip（前端显示「已中止」）
            for item in plan:
                results.setdefault(item["id"], "skip")
            with self._lock:
                self._queue_run = None
                self._round_result = results
            # 轮次结束先于自动退出：壳侧拿到结局后再进入关窗，避免通知被关窗流程吞掉。
            ended = _round_ended_payload(results, needs_action_step,
                                         needs_action_outcome, failed_outcome)
            ended.update({"run_id": run_id, "ts_wall_ns": time.time_ns(),
                          "ts_mono_ns": time.monotonic_ns()})
            self._send_event_best_effort({
                "type": "event", "event": "round_ended", "data": ended,
            })
            # 「关闭后退出本程序」由「关闭游戏」步骤发起：整轮自然完成且步骤要过退出才发
            # auto_exit 事件 → shell 延迟关窗优雅退出（保证 worker 收尾先于窗口关闭）。
            if all_natural and self._controller.exit_requested:
                self._send_event_best_effort({"type": "event", "event": "auto_exit"})
            perf_sampler.set_domain_reader(None)
            perf_sampler.set_thread_labels(None)
            # 排空调试流、关闭运行目录；必须在 worker 置空前完成
            try:
                self._controller.debug.end_run()
            except Exception:  # noqa: BLE001
                pass
            # 运行级全局性质收尾：恢复用户原音量等
            try:
                self._controller.end_run()
            except Exception:  # noqa: BLE001
                pass
            logger.set_run_id(None)
            logger.set_round(None)
            with self._lock:
                if self._worker is threading.current_thread():
                    self._worker = None

    def stop(self, params):
        with self._lock:
            if self._closed:
                return (True, None, None)
            worker = self._worker
        if worker is not None and worker.is_alive():
            self._controller.stop()
        return (True, None, None)

    def _resolve_target(self, target, params=None) -> str:
        """逻辑目标名 → 可打开地址；未知目标返回空串。

        静态目标来自 `remote_meta.EXTERNAL_TARGETS`；`download` 按请求里的
        `source` / `channel` 两个枚举计算发布页（地址不由调用方给定）；`announcement`
        取本进程最近一次解析结果——前端不传递 URL，因此即使前端被完全控制，
        也只能请求这几个目标，无法指定打开哪里。
        """
        if not isinstance(target, str):
            return ""
        if target in EXTERNAL_TARGETS:
            return EXTERNAL_TARGETS[target]
        if target == "download":
            source = params.get("source") if isinstance(params, dict) else None
            channel = params.get("channel") if isinstance(params, dict) else None
            return resolve_download_page(source, channel)
        if target == "announcement":
            with self._lock:
                return self._remote_urls.get("announcement", "")
        return ""

    def open_vigembus_download(self, params):
        """在用户默认浏览器打开 ViGEmBus 官方下载页，引导安装驱动。

        训练/运行必需的内核驱动无法随包 app-local 分发，只能由用户手动安装一次。
        地址由本进程固定，不接受调用方传 URL；返回是否已打开发布页。
        """
        import webbrowser
        url = EXTERNAL_TARGETS["vigembus"]
        try:
            webbrowser.open(url)
            return (True, {"opened": url}, None)
        except Exception as exc:  # noqa: BLE001
            return (False, None, f"打开 ViGEmBus 下载页失败: {exc}")

    def open_external_url(self, params):
        """按**逻辑目标名**在默认浏览器打开官方地址（关于页跳转 / 公告详情 / 下载页）。

        调用方只报「打开哪个目标」（`target`），不报「打开哪里」——地址一律由本进程
        决定：静态目标查 `EXTERNAL_TARGETS`，下载页按 `source` / `channel` 枚举计算，
        公告取已校验过的远程地址。放行前再过一次 `is_openable_url` 作纵深防御：不论
        地址从哪条路径攒出来，都逃不过官方白名单。
        """
        import webbrowser
        url = self._resolve_target(params.get("target"), params)
        if not url:
            return (False, None, f"未知或暂不可用的外部目标: {params.get('target')!r}")
        if not is_openable_url(url):
            return (False, None, "目标地址不在允许范围内")
        try:
            webbrowser.open(url)
            return (True, {"opened": url}, None)
        except Exception as exc:  # noqa: BLE001
            return (False, None, f"打开链接失败: {exc}")

    def open_user_data_folder(self, params):
        """用资源管理器打开用户数据目录（%APPDATA%/MaaRacingMaster）。

        可选 ``subpath`` 指向目录内的子目录（如资产安装位置）；只接受相对路径，
        拒绝绝对路径、盘符与 ``..``，解析后再次确认仍在用户数据目录内。
        目录不存在时自动创建，避免首次运行即报错。os.startfile 是 Windows
        原生调起关联程序的方式，比 subprocess.Popen(['explorer', path]) 更稳。
        """
        root = user_data_dir()
        path = root
        sub = params.get("subpath") if isinstance(params, dict) else None
        if sub is not None:
            if not isinstance(sub, str) or not sub.strip():
                return (False, None, "子目录必须是非空相对路径")
            rel = Path(sub.strip())
            if rel.is_absolute() or (rel.parts and ":" in rel.parts[0]) or ".." in rel.parts:
                return (False, None, "子目录必须位于用户数据目录内")
            path = (root / rel).resolve()
            try:
                path.relative_to(root.resolve())
            except ValueError:
                return (False, None, "子目录必须位于用户数据目录内")
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))  # type: ignore[attr-defined]  # Windows 特有
            return (True, {"path": str(path)}, None)
        except Exception as exc:  # noqa: BLE001
            return (False, None, f"打开文件夹失败: {exc}")

    def _asset_installer_for(self, params) -> tuple[Any | None, str | None]:
        """按插件 manifest 的通用声明取安装器；core 不硬编码任何模块实现。"""
        module_id = params.get("module_id") if isinstance(params, dict) else None
        if not module_id or module_id not in MODULE_REGISTRY:
            return None, "未知模块"
        ref = plugin_declared_ref(module_id, "ASSET_INSTALLER")
        if not ref:
            return None, "该模块未声明资产安装能力"
        installer = self._asset_installers.get(module_id)
        if installer is None:
            # 第三方插件的错误声明只让本模块不可用，不能把宿主 RPC 打断
            try:
                installer = load_plugin_ref(module_id, ref)()
            except (ImportError, AttributeError, TypeError, ValueError) as exc:
                return None, f"插件声明的安装器不可用: {exc}"
            self._asset_installers[module_id] = installer
        return installer, None

    def _install_busy(self) -> bool:
        return any(
            installer.status().phase in _INSTALL_ACTIVE_PHASES
            for installer in getattr(self, "_asset_installers", {}).values()
        )

    def install_asset_start(self, params):
        """启动插件自有资产安装；URL、目标文件名与校验值全部来自插件/构建描述。

        资产必须落于 `paths.module_data_dir()`（`data/<manifest.ID>/`），禁下进程序根
        （整目录替换式升级会抹掉），也不维护全局 `latest` 指针。
        """
        with self._lock:
            if self._closed:
                return (False, None, "正在关闭，无法安装资产")
            if self._update_freeze:
                return (False, None, "升级准备中，暂不能安装资产")
            if self._worker is not None:
                return (False, None, "任务运行中，暂不能安装资产")
            if self._install_busy():
                return (False, None, "资产安装进行中")
            installer, err = self._asset_installer_for(params)
            if err or installer is None:
                return (False, None, err or "模块未声明资产安装能力")
            accepted, payload = installer.start()
        if not accepted:
            return (False, None, str(payload))
        data = _install_status_dict(payload)
        data.update(self._install_display_fields(_install_module_id(params)))
        return (True, data, None)

    def install_asset_cancel(self, params):
        installer, err = self._asset_installer_for(params)
        if err or installer is None:
            return (False, None, err or "模块未声明资产安装能力")
        data = _install_status_dict(installer.cancel())
        data.update(self._install_display_fields(_install_module_id(params)))
        return (True, data, None)

    def install_asset_remove(self, params):
        """删除插件自有的受管资产；与安装、任务运行同样双向互斥。"""
        with self._lock:
            if self._closed:
                return (False, None, "正在关闭，无法删除资产")
            if self._update_freeze:
                return (False, None, "升级准备中，暂不能删除资产")
            if self._worker is not None:
                return (False, None, "任务运行中，暂不能删除资产")
            if self._install_busy():
                return (False, None, "资产安装进行中")
            installer, err = self._asset_installer_for(params)
            if err or installer is None:
                return (False, None, err or "模块未声明资产安装能力")
            remover = getattr(installer, "remove", None)
            if not callable(remover):
                return (False, None, "该模块不支持删除资产")
            result = cast("Any", remover())
            accepted, payload = result
        if not accepted:
            return (False, None, str(payload))
        data = _install_status_dict(payload)
        data.update(self._install_display_fields(_install_module_id(params)))
        return (True, data, None)

    @staticmethod
    def _install_display_fields(module_id) -> dict:
        """安装入口的显示文案与显隐条件来自插件声明，宿主不硬编码任何模块语义。"""
        label = plugin_declared_ref(module_id, "ASSET_INSTALLER_LABEL") or "资产"
        hint = plugin_declared_ref(module_id, "ASSET_INSTALLER_MISSING_HINT") or ""
        data: dict[str, Any] = {"label": label, "missing_hint": hint}
        cond = _install_visible_if(module_id)
        if cond:
            data["visible_if"] = cond
        return data

    @staticmethod
    def _install_can_remove(installer) -> bool:
        """安装器是否声明了可删除的受管资产；未声明按不可删除处理。"""
        probe = getattr(installer, "can_remove", None)
        try:
            return bool(probe()) if callable(probe) else False
        except Exception:  # 插件探测出错只让删除入口不出现，不打断状态 RPC
            return False

    def install_asset_status(self, params):
        module_id = _install_module_id(params)
        supported = bool(plugin_declared_ref(module_id, "ASSET_INSTALLER")) if module_id else False
        # 声明了安装能力就懒加载安装器，才能读到真实的按需可用性。否则首次查询
        # （用户还没点过安装）installer 恒为 None，needs_install 被硬编码成 False，
        # 模型已就绪与缺模型两种状态在界面上无从区分。
        installer = None
        if supported:
            installer, _err = self._asset_installer_for(params)
        if installer is None:
            data = {
                "task_id": "", "phase": "idle", "revision": 0, "downloaded": 0,
                "total": 0, "source": "", "error": None,
                "supported": supported, "needs_install": False, "can_remove": False,
            }
            data.update(self._install_display_fields(module_id))
            return (True, data, None)
        data = _install_status_dict(installer.status())
        data["supported"] = supported
        needs = getattr(installer, "needs_install", None)
        try:
            data["needs_install"] = bool(needs()) if callable(needs) else False
        except Exception as exc:  # 插件可用性查询出错只降级展示，不打断状态 RPC
            logger.log(f"[资产安装] {module_id} 可用性查询失败，按无需安装处理: {exc!r}",
                       "WARNING")
            data["needs_install"] = False
        data["can_remove"] = self._install_can_remove(installer)
        data.update(self._install_display_fields(module_id))
        return (True, data, None)

    def get_data_usage(self, params):
        """用户数据目录各分类的占用与文件数（设置页「调试文件夹」面板用）。

        同步统计：本机 3.6 万个文件合计约 0.08s（口径见 _dir_usage），不必异步或缓存。
        目录不存在时该行按 0 计，前端仍照常列出全部分类。
        """
        dirs = []
        total = 0
        for key, label, path_of in _USER_DATA_CATEGORIES:
            size, files = _dir_usage(path_of())
            dirs.append({"key": key, "label": label, "bytes": size, "files": files})
            total += size
        return (True, {"root": str(user_data_dir()), "total": total, "dirs": dirs}, None)

    def get_registry_optimizations(self, params):
        """读取全部注册表优化项的当前状态（启动体检 + 设置页优化中心共用）。

        判定：值缺失按 default（系统默认）判定 —— default 非 0 即视为未优化，
        与"Windows 默认行为 = 功能开启"的语义一致（写入一次后值恒存在，不再打扰）。
        非 Windows 平台返回空列表，前端静默跳过。
        """
        items = []
        ignored_ids = set(_get_ignored_prompt_ids())
        for opt in _REGISTRY_OPTIMIZATIONS:
            if opt.get("kind") == "noopenwith":
                # NoOpenWith 标记型：全部路径存在标记 = 已优化；current 归一化为 0/1 供前端展示
                all_present = all(
                    _reg_value_exists(opt["hive"], p, opt["value_name"]) for p in opt["paths"]
                )
                current = 0 if all_present else 1
                optimized = all_present
            elif opt.get("kind") == "protocol_command":
                # 协议空处理程序型：全部路径存在 shell\open\command = 已优化
                all_present = all(_protocol_command_exists(opt["hive"], p) for p in opt["paths"])
                current = 0 if all_present else 1
                optimized = all_present
            else:  # dword
                current = _read_reg_dword(opt["hive"], opt["path"], opt["value_name"])
                effective = opt["default"] if current is None else current
                optimized = effective == opt["optimized"]
            # 可用性：目标应用包已注册时（协议有真实处理程序、不会弹窗）项"无需优化"，
            # 前端不展示操作按钮、体检自动跳过；set 端对优化（写 0）也会拒绝兜底。
            unavailable = bool(opt.get("appx_absent")) and _appx_package_registered(opt["appx_absent"])
            items.append({
                "id": opt["id"],
                "kind": opt["kind"],
                "name": opt["name"],
                "effect": opt["effect"],
                "hive": opt["hive"],
                "path": opt["path"],
                "paths": list(opt.get("paths", (opt["path"],))),
                "value_name": opt["value_name"],
                "current": current,
                "optimized": optimized,
                "available": not unavailable,
                "default": opt["default"],
                "optimized_value": opt["optimized"],
                "needs_admin": opt["needs_admin"],
                "detail": opt["detail"],
                "unavailable_note": (
                    f"检测到 {opt['appx_absent']} 已安装：协议由系统正常注册、不会弹窗，本项无需处理。"
                    if unavailable else ""
                ),
                "options": opt["options"],
                "apply_label": opt["apply_label"],
                "restore_label": opt["restore_label"],
                "prompt_ignored": opt["id"] in ignored_ids,
            })
        return (True, {"items": items}, None)

    def get_optional_dependencies(self, params):
        """读取可选依赖就绪状态（环境中心「可选依赖」tab 专用）。

        收录判据：缺失不阻断核心功能、降级路径一句话说得清、修复动作可引导；
        硬前置（.NET / WebView2 等，缺失即无法运行）不进本列表。
        ViGEmBus 状态复用 gamepad_available()（与启动拦截 VIGEM_BUS_MISSING 同源，
        结果已缓存，重复调用零开销）；字体项由前端自检——document.fonts.check 是
        渲染层的真源，注册表/字体枚举都代替不了，故不经本接口返回。
        """
        try:
            ready = self._controller.gamepad_available()
        except Exception:  # noqa: BLE001
            ready = False
        items = [{
            "id": "vigembus",
            "name": "手柄驱动 ViGEmBus",
            "effect": "后台手柄点击方式依赖。未安装时自动降级前台鼠标点击，"
                      "仅显示视图与前台鼠标方式不受影响。",
            "state": "ready" if ready else "missing",
            "degrade": "自动降级前台鼠标点击",
            "guide_target": "vigembus",
            "guide_label": "打开驱动发布页",
            "official": "github.com/nefarius/ViGEmBus",
            "detail": "内核级驱动无法随程序分发：只引导到官方发布页，由你自行下载安装"
                      "（不代装），装后重试即可。",
        }]
        return (True, {"items": items}, None)

    def set_optimization_prompt_ignored(self, params):
        """忽略/恢复某优化项的启动提醒（按项持久化到 profile）。

        只影响启动体检弹窗；权限优化中心仍可见可手动操作——新增优化项 id
        不在忽略列表，照常提醒（用户顾虑：全局忽略会误伤未来新增项，故按项记录）。
        """
        opt_id = params.get("id")
        ignored = bool(params.get("ignored"))
        if not any(o["id"] == opt_id for o in _REGISTRY_OPTIMIZATIONS):
            return (False, None, f"未知优化项: {opt_id}")
        ids = [i for i in _get_ignored_prompt_ids() if i != opt_id]
        if ignored:
            ids.append(opt_id)
        _set_ignored_prompt_ids(ids)
        logger.log(f"优化项 {opt_id} 启动提醒{'已忽略' if ignored else '已恢复'}", "DEBUG")
        return (True, {"id": opt_id, "ignored": ignored}, None)

    def set_registry_optimization(self, params):
        """写入指定优化项的注册表值（id + value），写后回读确认。

        HKLM 项需要管理员权限：发布版 sidecar 经 MaaRacingMaster.Shell UAC 提权可写；
        开发模式非管理员终端会收到带指引的明确错误。
        """
        import winreg

        opt_id = params.get("id")
        value = params.get("value")
        opt = next((o for o in _REGISTRY_OPTIMIZATIONS if o["id"] == opt_id), None)
        if opt is None:
            return (False, None, f"未知优化项: {opt_id}")
        if not isinstance(value, int):
            return (False, None, f"value 必须为整数，收到: {value!r}")
        hive = winreg.HKEY_CURRENT_USER if opt["hive"] == "HKCU" else winreg.HKEY_LOCAL_MACHINE
        if opt.get("kind") == "protocol_command":
            # 协议空处理程序型：0 = 补 NoOpenWith + 空 shell\open\command（屏蔽）；
            # 1 = 删 NoOpenWith + 删空 shell 子树（恢复默认弹窗）。
            # 目标应用已安装时协议有真实处理程序，写空 command 反而拦截正常唤起 → 拒绝优化。
            if value == 0 and opt.get("appx_absent") and _appx_package_registered(opt["appx_absent"]):
                return (False, None, f"检测到 {opt['appx_absent']} 已安装，协议有真实处理程序不会弹窗，无需屏蔽")
            try:
                for path in opt["paths"]:
                    with winreg.CreateKey(hive, path) as key:
                        if value == 0:
                            winreg.SetValueEx(key, opt["value_name"], 0, winreg.REG_SZ, "")
                        else:
                            try:
                                winreg.DeleteValue(key, opt["value_name"])
                            except FileNotFoundError:
                                pass  # 已不存在 = 目标状态，幂等
                    if value == 0:
                        with winreg.CreateKey(hive, path + r"\shell\open\command") as key:
                            winreg.SetValueEx(key, None, 0, winreg.REG_SZ, "")
                    else:
                        _delete_protocol_shell_tree(opt["hive"], path)
            except OSError as exc:
                logger.log(f"[sidecar] 协议优化项 {opt_id} 写入失败: {exc!r}", "WARNING")
                return (False, None, f"写入注册表失败: {exc}")
            if value == 0:
                confirmed = all(_protocol_command_exists(opt["hive"], p) for p in opt["paths"])
            else:
                confirmed = not any(_protocol_command_exists(opt["hive"], p) for p in opt["paths"])
            if not confirmed:
                return (False, None, "写入后回读异常（shell\\open\\command 未达目标状态）")
            state = "已优化" if value == opt["optimized"] else "已恢复系统默认"
            logger.log(f"注册表优化项 {opt_id} {state}（protocol_command={'补空处理程序' if value == 0 else '已删除'}）", "INFO")
            return (True, {"id": opt_id, "value": value, "optimized": value == opt["optimized"]}, None)
        if opt.get("kind") == "noopenwith":
            # 标记型：0 = 在全部路径写 NoOpenWith（屏蔽）；1 = 删除标记（恢复默认弹窗）
            try:
                for path in opt["paths"]:
                    with winreg.CreateKey(hive, path) as key:
                        if value == 0:
                            winreg.SetValueEx(key, opt["value_name"], 0, winreg.REG_SZ, "")
                        else:
                            try:
                                winreg.DeleteValue(key, opt["value_name"])
                            except FileNotFoundError:
                                pass  # 已不存在 = 目标状态，幂等
            except OSError as exc:
                logger.log(f"[sidecar] 标记优化项 {opt_id} 写入失败: {exc!r}", "WARNING")
                return (False, None, f"写入注册表失败: {exc}")
            if value == 0:
                confirmed = all(
                    _reg_value_exists(opt["hive"], p, opt["value_name"]) for p in opt["paths"]
                )
            else:
                confirmed = not any(
                    _reg_value_exists(opt["hive"], p, opt["value_name"]) for p in opt["paths"]
                )
            if not confirmed:
                return (False, None, f"写入后回读异常（{opt['value_name']} 未达目标状态）")
            state = "已优化" if value == opt["optimized"] else "已恢复系统默认"
            logger.log(f"注册表优化项 {opt_id} {state}（标记 {opt['value_name']}={value}）", "INFO")
            return (True, {"id": opt_id, "value": value, "optimized": value == opt["optimized"]}, None)
        # dword 型：CreateKey 补建 + 写值 + 回读确认
        try:
            with winreg.CreateKey(hive, opt["path"]) as key:
                winreg.SetValueEx(key, opt["value_name"], 0, winreg.REG_DWORD, value)
                confirm, _vtype = winreg.QueryValueEx(key, opt["value_name"])
        except OSError as exc:
            logger.log(f"[sidecar] 数值优化项 {opt_id} 写入失败: {exc!r}", "WARNING")
            if opt["needs_admin"] and getattr(exc, "winerror", None) == 5:
                return (False, None, "该项位于 HKLM，需要管理员权限（请以管理员身份运行程序后重试）")
            return (False, None, f"写入注册表失败: {exc}")
        if confirm != value:
            return (False, None, f"写入后回读异常（{opt['value_name']}={confirm}）")
        state = "已优化" if value == opt["optimized"] else "已恢复系统默认"
        logger.log(f"注册表优化项 {opt_id} {state}（{opt['value_name']}={value}）", "INFO")
        return (True, {"id": opt_id, "value": value, "optimized": value == opt["optimized"]}, None)

    # ---------- 关于页：检查更新 / 公告 ----------

    _GITHUB_REPO = GITHUB_REPO  # 唯一真源在 remote_meta（与官方域白名单同源，避免两处副本漂移）
    # CNB 镜像仓库（cnb.cool/MaaRacingMaster/MAIN）：git 由 mirror-to-cnb.yml 同步，
    # Release 资产由 release.yml 的 cnb-release 推送，但没有匿名 releases API。
    # 「检测更新」改读版本标记文件 docs/latest_release.json
    # （由发版提交携带、随 tag 落点入库；master 受分支保护，CI 不回写）——CNB 优先（国内快），
    # GitHub raw / GitHub API 兜底。公告同理 CNB raw 优先。
    # 所有源都只是「取字节」；「这些字节能不能信」由 remote_meta 的校验器统一判定。
    _CNB_RAW_BASE = f"https://cnb.cool/{CNB_REPO}/-/git/raw/master"
    _CNB_RELEASE_URL = f"{_CNB_RAW_BASE}/docs/latest_release.json"
    _GITHUB_RELEASE_URL = f"https://raw.githubusercontent.com/{_GITHUB_REPO}/master/docs/latest_release.json"
    _GITHUB_API_RELEASE_URL = f"https://api.github.com/repos/{_GITHUB_REPO}/releases/latest"
    _RELEASE_URLS = (
        _CNB_RELEASE_URL,
        _GITHUB_RELEASE_URL,
        _GITHUB_API_RELEASE_URL,
    )
    # 显式选 GitHub 时不回退 CNB：更新源按钮是用户选择，不能悄悄换源。
    _RELEASE_URLS_GITHUB = (
        _GITHUB_RELEASE_URL,
        _GITHUB_API_RELEASE_URL,
    )
    _ANNOUNCEMENT_URLS = (
        f"{_CNB_RAW_BASE}/docs/announcement.json",
        f"https://raw.githubusercontent.com/{_GITHUB_REPO}/master/docs/announcement.json",
        f"https://cdn.jsdelivr.net/gh/{_GITHUB_REPO}@master/docs/announcement.json",
    )
    _NET_TIMEOUT = 4.0  # 秒（手动触发可接受）

    @staticmethod
    def _http_get(url: str) -> str:
        """带 UA 的 GET，超时返回空串；不抛网络异常（由调用方处理结果断言）。"""
        req = Request(url, headers={"User-Agent": f"MaaRacingMaster/{__version__}"})
        with urlopen(req, timeout=SidecarService._NET_TIMEOUT) as resp:
            return resp.read().decode("utf-8")

    def check_update(self, params):
        """查最新版本与当前版本比较。仅手动触发（GUI 按钮）。

        多源顺序（CNB 优先，2026-09-04）：CNB raw 版本标记 → GitHub raw 版本标记 →
        GitHub API releases/latest。前两者读发版提交携带的 docs/latest_release.json
        （{tag, version, published_at, download_url}）；最后回退官方 API 原生字段。
        `params.source` 可选 `cnb`（默认）或 `github`：选 GitHub 时只查 GitHub 两源，
        不悄悄回退 CNB；返回值带 `source` 说明实际命中的源。

        每个源都过同一个校验器（`remote_meta.parse_release`）：tag 不合规的源按
        「该源不可用」跳过、继续 fallback。`download_url` 只接受官方域，不合规即回退
        官方 release 页——远程数据不得决定把用户带去哪个站点。
        """
        source = "github" if isinstance(params, dict) and params.get("source") == "github" else "cnb"
        urls = self._RELEASE_URLS_GITHUB if source == "github" else self._RELEASE_URLS
        latest: str | None = None
        published = ""
        download_url = ""
        used = source
        for url in urls:
            try:
                rel = parse_release(json.loads(self._http_get(url)))
            except HTTPError as exc:
                if exc.code == 404 and url == self._GITHUB_API_RELEASE_URL:
                    # 仅 GitHub 官方 API 的 404 权威判定「仓库无 release」；CNB raw 404
                    # 只说明标记文件尚未生成（发版前），继续尝试后续源。
                    return (True, {"has_update": False, "error": None,
                                   "status": "no_release", "source": used}, None)
                continue
            except (URLError, TimeoutError, OSError, ValueError, TypeError):
                continue
            if rel is None:
                continue
            latest = rel["tag"]
            published = rel["published_at"]
            download_url = rel["download_url"] or EXTERNAL_TARGETS["release"]
            used = "cnb" if url == self._CNB_RELEASE_URL else "github"
            break
        if latest is None:
            return (True, {"has_update": False, "error": "无法连接到更新服务器，请稍后再试",
                           "status": "network", "source": source}, None)

        cur = ".".join(str(x) for x in self._version_tuple())
        has_update = self._compare_versions(latest, cur) > 0
        return (True, {
            "has_update": has_update,
            "latest_tag": latest,
            "published_at": published,
            "download_url": download_url,
            "error": None,
            "status": "ok",
            "source": used,
        }, None)

    def fetch_announcement(self, params):
        """拉取公告（CNB raw 优先 → GitHub raw → jsdelivr）。过期返回空；数据异常返回空。

        每个源都过同一个校验器（`remote_meta.parse_announcement`）：不合规的源按
        「本条无效」跳过、继续 fallback，不存在「先渲染再校验」的路径。全部源都不可用时
        返回 level=none（前端显示「暂无公告」），不影响启动。
        """
        today = datetime.now().strftime("%Y-%m-%d")
        for url in self._ANNOUNCEMENT_URLS:
            try:
                data = json.loads(self._http_get(url))
            except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError):
                continue
            ann = parse_announcement(data)
            if ann is None or is_expired(ann["effective_until"], today):
                continue  # 无效/过期公告：跳过该源，继续 fallback
            with self._lock:
                # 详情地址留在本进程：前端只按目标名请求打开（见 _resolve_target）
                self._remote_urls["announcement"] = ann["url"]
            return (True, ann, None)
        return (True, {"title": "", "body": "", "level": "none", "date": "", "url": "", "url_text": ""}, None)

    @staticmethod
    def _version_tuple() -> tuple:
        """当前版本 → (主, 次, 修) 元组；dev 后缀取基线。异常回退 (0,0,0)。"""
        import re
        raw = __version__.split("+")[0].split("-")[0]
        m = re.match(r"(\d+)\.(\d+)\.(\d+)", raw)
        if not m:
            return (0, 0, 0)
        return tuple(int(x) for x in m.groups())

    @staticmethod
    def _compare_versions(a: str, b: str) -> int:
        """semver 三段比较，返回 a-b 的符号（>0 表示 a 较新）。非数字段按 0 处理。"""
        import re
        def key(s):
            nums = re.findall(r"\d+", s) or ["0"]
            return tuple(int(x) for x in nums[:3] + ["0"] * (3 - len(nums)))
        ka, kb = key(a), key(b)
        return (ka > kb) - (ka < kb)

    def fetch_logs(self, params):
        # 环形缓冲下「已返回行数」当游标语义失效，改用单调序列号。
        # 初值 0 → 首次拉取返回全部历史（现有行为保留）。
        # 双格式过渡（契约 §8 第 4-5 步）：结构化通道 get_events_since 为单一事实源，
        # legacy lines 由 log 事件的 GUI 投影派生——与旧 get_lines_since 输出逐字节一致，
        # 旧前端零感知；新前端吃 events（含组事件），truncated/gap 显式字段不再伪装文本行。
        events, new_seq, truncated, gap = logger.get_events_since(self._last_log_seq, "INFO")
        self._last_log_seq = new_seq
        result = []
        if truncated:
            result.append("[!!] 日志界面因落后过多已自动截断，以下为最新日志")
        result.extend(Logger._project_gui(e) for e in events if e["event_type"] == "log")
        return (True, {
            "lines": result,
            "events": events,
            "next_seq": new_seq,
            "truncated": truncated,
            "gap": gap,
            "session_id": logger.session_id,
            "schema_version": Logger.SCHEMA_VERSION,
        }, None)

    def get_module_dashboard(self, params):
        """数据看板内容路由：统一 block 契约，不持有任何模块业务字段。

        - 新模块：``DASHBOARD_CONTRACT`` + ``read_dashboard()``，载荷经共享 schema 校验；
        - 内置步骤 / 未声明看板 / 无内容：空 blocks 或明确错误。

        只用类方法，不创建模块实例；单块非法只丢弃该块并记 WARNING。
        """
        module_id = params.get("module_id") if isinstance(params, dict) else None
        if module_id in BUILTIN_STEPS:
            return (False, None, "内置步骤没有数据看板")
        cls = MODULE_REGISTRY.get(module_id) if isinstance(module_id, str) else None
        if cls is None:
            return (False, None, f"模块不存在: {module_id}")

        contract = getattr(cls, "DASHBOARD_CONTRACT", None)
        if contract == 0:
            return (False, None, f"{module_id} 的看板尚未实现（DASHBOARD_CONTRACT=0）")
        if not declares_dashboard(cls):
            return (False, None, f"{module_id} 未声明数据看板")

        try:
            if contract is not None:
                if contract != DASHBOARD_CONTRACT_VERSION:
                    return (False, None, f"{module_id} 看板契约版本不支持: {contract!r}")
                if not overrides_classmethod(cls, "read_dashboard"):
                    return (False, None, f"{module_id} 声明了看板契约但未实现 read_dashboard")
                payload = cls.read_dashboard()
            else:
                payload = {"version": DASHBOARD_CONTRACT_VERSION, "blocks": []}
        except Exception as exc:  # noqa: BLE001 —— 模块实现失败不得打崩 sidecar
            return (False, None, f"读看板失败: {exc!r}")

        if payload is None:
            payload = {"version": DASHBOARD_CONTRACT_VERSION, "blocks": []}
        try:
            normalized, warnings = normalize_dashboard(payload)
        except DashboardContractError as exc:
            return (False, None, str(exc))
        for warning in warnings:
            logger.log(f"[dashboard] {module_id}: {warning}", "WARNING")
        return (True, normalized, None)

    # ---------- 调试页 ----------

    def get_debug_state(self, params):
        debug = self._controller.debug
        status = debug.status()
        return (True, {
            "debug_mode": bool(getattr(self._controller, "_debug_mode", False)),
            "peep_enabled": bool(debug.peep_enabled),
            "click_mode": self._controller.click_mode,
            "intent_mode": self._controller.intent_mode,
            "emergency_stop_enabled": bool(getattr(self._controller, "_emergency_stop_enabled", False)),
            "file_logging": logger.file_logging,
            "mute_game": bool(self._controller.mute_game_enabled),
            "boost_priority": bool(self._boost_priority_enabled),
            # 运行级调试流元数据：前端状态行/预览标注用
            "debug_run": status.get("run_id"),
            "debug_owner": status.get("owner"),
            "debug_label": status.get("label"),
            "debug_stage": status.get("stage"),
            "debug_seq": status.get("seq"),
            "peep_state": status.get("peep_state"),
            "debug_degraded": bool(status.get("degraded")),
            "debug_counters": status.get("counters") or {},
        }, None)

    def _persist_debug_flag(self, key: str, value) -> None:
        """debug 分段单键持久化：读—改—写与服务锁同临界区，防并发读改写互相覆盖。"""
        with self._lock:
            cur = _load_profile().get("debug")
            cur = dict(cur) if isinstance(cur, dict) else {}
            cur[key] = value
            _save_profile({"debug": cur})

    def set_debug_mode(self, params):
        enabled = bool(params.get("enabled", False))
        with self._lock:
            self._controller.set_debug_mode(enabled)
            self._persist_debug_flag("debug_mode", bool(enabled))
        logger.log(f"调试截图模式: {'开启' if enabled else '关闭'}")
        return (True, {"debug_mode": enabled,
                       "effective_seq": getattr(self._controller.debug,
                                                "last_toggle_seq", 0)}, None)

    def set_file_logging(self, params):
        """日志记录开关：开启后才把日志写入磁盘（user_data_dir/logs，每次开启新建文件）。"""
        enabled = bool(params.get("enabled", False))
        with self._lock:
            logger.set_file_logging(enabled)
            self._persist_debug_flag("file_logging", bool(enabled))
        logger.log(f"日志记录(写盘): {'开启' if enabled else '关闭'}")
        return (True, {"file_logging": enabled}, None)

    def set_peep(self, params):
        # peep 是会话内开关：不写 profile，启动保持默认关
        enabled = bool(params.get("enabled", False))
        if enabled:
            self._controller.debug.enable_peep()
        else:
            self._controller.debug.disable_peep()
        logger.log(f"PEEP 实时预览: {'开启' if enabled else '关闭'}")
        return (True, {"peep_enabled": enabled,
                       "effective_seq": getattr(self._controller.debug,
                                                "last_toggle_seq", 0)}, None)

    def get_peep_frame(self, params):
        """取最新 PEEP 帧与元数据。

        请求可带 `after_seq`：与最新序号相同时返回 `state=same`、不重编码。
        帧由调试流 IO 线程编码，本方法只做 base64 与元数据透传。
        """
        import base64
        after = params.get("after_seq")
        try:
            after = int(after) if after is not None else None
        except (TypeError, ValueError):
            after = None
        data = dict(self._controller.debug.get_peep_frame(after))
        frame = data.get("frame")
        data["frame"] = (base64.b64encode(frame).decode("ascii")
                         if isinstance(frame, (bytes, bytearray)) else None)
        return (True, data, None)

    def set_emergency_stop(self, params):
        # 防呆：不写 profile——沿用上次的开启态会让「两键即停」在用户没预期时触发，
        # 安全阀每次启动由本人重新拧开。
        enabled = bool(params.get("enabled", False))
        self._controller.set_emergency_stop(enabled)
        return (True, {"emergency_stop_enabled": enabled}, None)

    def set_click_mode(self, params):
        """切换点击方式：real / bg_winpos / bg_cursor（闭集见 core.clicker.CLICK_MODES）。

        模式持久化到 profile（debug.click_mode），下次启动由 _restore_profile 回填。
        """
        mode = params.get("mode", "real")
        try:
            with self._lock:
                self._controller.set_click_mode(mode)
                self._persist_debug_flag("click_mode", mode)
        except ValueError as e:
            return (False, None, str(e))
        logger.log(f"点击方式: {mode}")
        return (True, {"click_mode": mode}, None)

    def set_intent_mode(self, params):
        """切换意图开关（仅显示意图）：开启后程序只导航到目标、不确认点击，由用户自己按。

        持久化到 profile（debug.intent_mode），下次启动由 _restore_profile 回填。
        """
        enabled = bool(params.get("enabled", False))
        with self._lock:
            self._controller.set_intent_mode(enabled)
            self._persist_debug_flag("intent_mode", enabled)
        logger.log(f"仅显示意图: {'开启' if enabled else '关闭'}")
        return (True, {"intent_mode": enabled}, None)

    def pick_game_exe(self, params):
        """弹系统文件选择框挑游戏主程序（前端「浏览…」按钮用）。取消返回空串。"""
        try:
            path = _pick_exe_dialog()
        except Exception as exc:  # noqa: BLE001 —— 弹窗失败不能拖垮整个服务
            return (False, None, f"打开文件选择框失败: {exc!r}")
        return (True, {"path": path}, None)

    def set_mute_game(self, params):
        """「运行选项」运行时静音游戏开关：运行期间静音游戏，结束后恢复 100%。

        静音/恢复动作由 controller.start_module 的 finally 统一执行（任何停止路径都恢复）；
        此处只改开关并持久化到 profile（debug.mute_game）。
        """
        enabled = bool(params.get("enabled", False))
        with self._lock:
            self._controller.set_mute_game(enabled)
            self._persist_debug_flag("mute_game", enabled)
        logger.log(f"运行时静音游戏: {'开启' if enabled else '关闭'}")
        return (True, {"mute_game": enabled}, None)

    def set_boost_priority(self, params):
        """「运行选项」性能优先开关：对本进程（sidecar）提 CPU/IO/内存优先级。

        立即生效（进程常驻，与运行时序解耦）；GPU 无公开优先级旋钮，显存争用
        由推理侧缓冲固定另行解决（见 core/process_priority.py 模块注）。"""
        enabled = bool(params.get("enabled", False))
        with self._lock:
            applied = process_priority.apply_boost() if enabled else process_priority.revert()
            self._boost_priority_enabled = enabled
            self._persist_debug_flag("boost_priority", enabled)
        action = "提级" if enabled else "恢复"
        logger.log(f"性能优先({action}): {process_priority.describe(applied)}",
                   "INFO" if enabled else "DEBUG")
        return (True, {"boost_priority": enabled}, None)

    def _on_achievement_unlock(self, global_id: str, entry: dict,
                               unlocked_ts: int | None = None) -> None:
        """引擎解锁回调（锁外调用）：通知开关开启时尽力发壳侧事件。

        载荷自足：提示条（标题 + 描述）、详情卡（档位 + 触发条件 + 解锁时间）都靠它
        渲染，前端不再回查 `get_achievements`（解锁瞬间的查询会与推送竞争）。
        事件送达尽力而为；壳侧负责前台/后台单通道显示与 Closing 闸门。
        """
        if not self._achievement_notify:
            return
        hidden = bool(entry.get("hidden"))
        self._send_event_best_effort({
            "type": "event", "event": "achievement_unlocked",
            "data": {
                "global_id": global_id,
                "title": entry.get("title", ""),
                "description": entry.get("description", ""),
                # 隐藏档的第四种视觉由 hidden 承担，与 get_view 口径一致
                "tier": "hidden" if hidden else entry.get("tier", "normal"),
                "hint": entry.get("hint", ""),
                "category": entry.get("category", ""),
                "mod_id": global_id.split(".", 1)[0],
                "unlocked_ts": unlocked_ts,
            },
        })

    def get_achievements(self, params):
        """成就页数据：注册目录 + 进度合并视图（隐藏项后端遮蔽）+ 通知开关态。

        `state` 告诉前端能不能读写：`ready` 正常；`frozen` 只读（不累计、不解锁、不能
        导入/重置，可以导出），具体原因看 `frozen_reason`——`version` 是存档由更高版本
        写入（升级程序后恢复），`corrupt` 是存档损坏且无法留备份（原文件保持不动）；
        `unavailable` 是引擎初始化失败。`repaired_backup` 非空表示本次启动修复过存档，
        值是原文件备份名，用于告知恢复路径。
        冻结后引擎返回的是空进度，原样渲染等于谎报「进度没了」。
        """
        engine = self._achievement_engine
        if engine is None:
            return (True, {"achievements": [], "notify": self._achievement_notify,
                           "state": "unavailable"}, None)
        return (True, {
            "achievements": engine.get_view(),
            "notify": self._achievement_notify,
            "state": "frozen" if engine.frozen else "ready",
            "frozen_reason": engine.frozen_reason,
            "repaired_backup": engine.repaired_backup,
            "store_version": engine.store_version,
            "supported_version": engine.supported_store_version,
        }, None)

    def set_achievement_notify(self, params):
        """成就解锁通知开关：关闭后仅写进度不弹通知；持久化到 profile（debug.achievement_notify）。"""
        enabled = bool(params.get("enabled", True))
        with self._lock:
            self._achievement_notify = enabled
            self._persist_debug_flag("achievement_notify", enabled)
        return (True, {"achievement_notify": enabled}, None)

    def note_ui_event(self, params):
        """UI 事件上报（开始/取消倒计时）：前端只报原始事件，时间窗在后端判定。

        为什么需要这条窄通道：开始运行的三秒倒计时是纯前端 `setTimeout`，倒计时中
        再点一次只 `clearTimeout`、不发任何 RPC，后端对这两个动作完全不知情。
        尽力而为：未知事件限频 WARNING 后忽略；上报失败不改变运行链路（契约 I1）。
        """
        event = (params or {}).get("event")
        if not isinstance(event, str) or event not in CORE_UI_EVENTS:
            _warn_unknown_ui_event(event)
            return (True, {"ignored": True}, None)
        now = time.monotonic()
        with self._achievement_ui_lock:
            prev = self._achievement_ui_last.get(event)
            self._achievement_ui_last[event] = now
        for kind in core_ui_facts(event, prev, now):
            # dedup_key 每条事实一个 uuid：UI 事件不重试、无需跨进程稳定，
            # 重复点击本身就是多个合法实例（契约去重只管同一条事实的重放）。
            achievement.report_fact(kind, f"{kind}::{uuid.uuid4().hex}", {})
        return (True, None, None)

    # ---------- 成就管理（导出 / 导入 / 重置） ----------

    def _achievement_engine_or_error(self):
        """引擎可用性闸：初始化降级时返回明确错误，不静默成功。"""
        if self._achievement_engine is None:
            return None, "成就功能不可用（引擎未初始化）"
        return self._achievement_engine, None

    def _refuse_achievement_write(self) -> str | None:
        """导入/重置要求当前未运行：避免与运行期写入竞争（_worker 非空 = slot 已占用）。"""
        if self._worker is not None:
            return "运行中不能导入或重置成就存档，请先停止"
        return None

    def export_achievements(self, params):
        """导出成就备份：弹系统保存框（路径不从前端进），把存档本体写到用户选的位置。"""
        engine, err = self._achievement_engine_or_error()
        if err or engine is None:   # helper 不变量：有引擎必无 err，此处只为收窄
            return (False, None, err)
        default_name = f"achievements_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        try:
            path = _pick_achievement_export_path(default_name)
        except Exception as exc:  # noqa: BLE001 —— 弹窗失败不拖垮服务
            return (False, None, f"打开保存对话框失败: {exc!r}")
        if not path:
            return (True, {"cancelled": True}, None)
        try:
            count = engine.export_store(Path(path))
        except achievement.AchievementStoreError as exc:
            return (False, None, str(exc))
        logger.log(f"[achievement] 已导出成就备份: {path}（{count} 条）", "INFO")
        return (True, {"path": path, "count": count}, None)

    def import_achievements(self, params):
        """导入成就备份：校验 → 备份现档 → 覆盖 → 内存态同步（不重启即生效）。

        「运行中禁止导入」分两段检查：弹窗前来一次是为免用户白选文件；选完文件后
        在 `_lock` 内**重新检查**再执行——文件对话框不占侧栏锁，用户完全可能在选
        文件期间点开始，只查一次等于把契约写成建议。
        """
        engine, err = self._achievement_engine_or_error()
        if err or engine is None:   # 同 export：helper 不变量，只为收窄
            return (False, None, err)
        with self._lock:
            refuse = self._refuse_achievement_write()
        if refuse:
            return (False, None, refuse)
        try:
            path = _pick_achievement_import_path()
        except Exception as exc:  # noqa: BLE001
            return (False, None, f"打开选择对话框失败: {exc!r}")
        if not path:
            return (True, {"cancelled": True}, None)
        try:
            with self._lock:
                refuse = self._refuse_achievement_write()
                if refuse:
                    return (False, None, refuse)
                count = engine.import_store(Path(path))
        except achievement.AchievementStoreError as exc:
            return (False, None, str(exc))
        logger.log(f"[achievement] 已导入成就备份: {path}（{count} 条）", "INFO")
        return (True, {"count": count}, None)

    def reset_achievements(self, params):
        """重置成就进度：仅支持 `scope="all"`（全清，含去重键集）。

        单项重置尚未开放：撤销单项会牵连依赖它的元成就，级联语义定案前不保留这条
        可达路径。非法/缺失/空值一律拒绝——绝不把看不懂的参数兜底成"全清"。
        检查与重置在同一锁区间：与 `start` 抢占同一个运行槽，不允许检查后插入启动。
        """
        engine, err = self._achievement_engine_or_error()
        if err or engine is None:   # 同 export：helper 不变量，只为收窄
            return (False, None, err)
        with self._lock:
            refuse = self._refuse_achievement_write()
            if refuse:
                return (False, None, refuse)
            scope = (params or {}).get("scope")
            if scope != "all":
                return (False, None, "仅支持全量重置（scope='all'），单项重置暂未开放")
            try:
                cleared = engine.reset(scope)
            except achievement.AchievementStoreError as exc:
                return (False, None, str(exc))
        # 时间窗基线一并作废：否则重置后第一次点「开始」会沿用重置前的计时，
        # 直接补发 *_repeat_fast，让人以为重置没生效（那是重置前的第二次点击）。
        with self._achievement_ui_lock:
            self._achievement_ui_last.clear()
        logger.log(f"[achievement] 已重置成就进度: {scope}（{cleared} 条）", "INFO")
        return (True, {"scope": scope, "cleared": cleared}, None)

    # ---------- 升级准备冻结 ----------

    def prepare_update(self, params):
        """升级准备第一步：原子「空闲检查＋冻结新任务」。

        空闲 = 未关闭且无模块 worker 在跑。空闲判定与冻结置位在同一个受理锁内
        完成——冻结之后到达的 start 在同一把锁里读到冻结位，不存在漏判窗口。
        重复准备幂等（已冻结直接确认成功）。busy 时原因点名竞争者，且**不置
        冻结位**（失败即无副作用，宿主无需解锁）。

        模型安装占用与模块 worker 同层竞争，均在本锁内检查：安装未结束时
        不进入冻结，避免升级替换内容树时安装器还在写用户数据区。
        """
        del params
        with self._lock:
            if self._closed:
                return (False, None, "正在关闭，无法进入升级准备")
            if self._worker is not None:
                return (False, None, "任务运行中，等待停止后再升级")
            if self._install_busy():
                return (False, None, "资产安装中，等待安装完成后再升级")
            self._update_freeze = True
            return (True, {"frozen": True}, None)

    def cancel_update_freeze(self, params):
        """解除升级准备冻结（幂等）：宿主提交失败/用户放弃时调用。"""
        del params
        with self._lock:
            self._update_freeze = False
        return (True, {"frozen": False}, None)

    def close(self, params):
        """shell 关闭前的业务清理：置 _closed + 停止 worker + 有界排空 + 关写盘句柄。

        关闭顺序（契约 N8）：拒绝新任务（`_closed=True`，start 入口据此拒绝）→
        停止信号 → 有界 join 模块 worker（其 finally 会停掉模块自己的常驻 worker
        并收尾业务组）→ 最后关 logger。超时不阻塞退出，但必须在关日志器前
        留下「worker 未退出」的明确告警——否则只剩 incomplete 组，分不清是
        正常中断还是关闭卡死。
        """
        with self._lock:
            self._closed = True
            worker = self._worker
        if worker is not None and worker.is_alive():
            self._controller.stop()
            if worker is not threading.current_thread():
                worker.join(timeout=self.WORKER_JOIN_TIMEOUT_S)
                if worker.is_alive():
                    logger.log(
                        f"[sidecar] 关闭时模块 worker 在 {self.WORKER_JOIN_TIMEOUT_S:.1f}s "
                        "内未退出，按有界排空继续收尾（未收尾组记 incomplete）", "WARNING")
        installers = list(getattr(self, "_asset_installers", {}).values())
        for installer in installers:
            installer.cancel()
        deadline = time.monotonic() + self.WORKER_JOIN_TIMEOUT_S
        for installer in installers:
            remaining = max(0.0, deadline - time.monotonic())
            if not installer.join(remaining):
                logger.log("[sidecar] 关闭时资产安装未在有界等待内退出，按有界排空继续收尾",
                           "WARNING")
        logger.log("sidecar 业务已停止", "DEBUG")
        logger.close()  # 关写盘句柄，flush 尾部（进程退出路径）
        return (True, None, None)

    def shutdown(self, params):
        """graceful shutdown：停止业务，响应后由 _dispatch 退出进程。"""
        return self.close(params)


def main() -> None:
    # DPI awareness 须最早设置：进程级语义，不继承 C# shell 配置（坐标换算前提）
    ensure_dpi_aware()
    # 日志写盘开关回读（profile.debug.file_logging，默认关）：须在 SidecarService
    # 构造前应用，让启动初期的日志也遵守开关状态
    _dbg = _load_profile().get("debug")
    logger.set_file_logging(bool(isinstance(_dbg, dict) and _dbg.get("file_logging", False)))
    # 框架侧落盘策略与界面开关无关（固定为「只在识别失败时留现场」）：须在任何
    # Toolkit.init_option 之前写好，否则框架读到的是上一次的配置。
    _apply_framework_policy()
    # 性能采样器常驻（随主进程起停；会话落盘随日志开关联动）
    ensure_perf_sampler_started()
    protocol_stdout = sys.stdout
    sys.stdout = _StdoutGuard()  # 后续一切 print 都走 stderr，协议通道纯净
    try:
        service = SidecarService(protocol_stdout)
    except Exception as exc:
        print(f"[sidecar] 初始化失败: {exc}", file=sys.stderr)
        _STDERR.flush()
        os._exit(1)
    service.run()
    # stdin 读到 EOF = 托管本进程的 shell 已断开。正常关闭走 shutdown handler 的
    # os._exit 先行退出、到不了这里；能到这里说明 shell 异常终止（崩溃/被不带 /T 杀）。
    # 此时非 daemon 的 handler 线程可能正卡在原生文件选择框（GetOpenFileNameW）等永不
    # 返回的用户输入，让进程赖着不退成孤儿 python.exe，连带抢虚拟手柄/框架资源。
    # best-effort 有界收尾（停 worker + flush 日志，close 内 join 已限 2s）后强制终结。
    try:
        service.close(None)
    except Exception:  # noqa: BLE001 —— 父进程已不在，收尾失败也不能拖住退出
        pass
    os._exit(0)


if __name__ == "__main__":
    main()
