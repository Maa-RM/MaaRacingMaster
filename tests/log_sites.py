# -*- coding: utf-8 -*-
"""日志站点登记处与全仓扫描器（归属 / 内容定界的机检真源）。

**登记单元 = 日志站点**：`(文件, 限定函数, 消息模板, 级别)` 四元组。白名单放行的
是**这个调用点**，不是这类文字——同一消息模板出现在同一函数的多个调用点，登记表
必须逐条对应（多重集相等），新增一处而不登记即红。

**覆盖口径**（与 `Logger.WRAPPER_FUNCS` 共享）：

- 直接调用 `logger.log(...)` 与它的别名（`lg = logger`、`log = logger.log`）；
- 跳过 `logger` 自身内部的转发帧；
- 级别下界取 `Logger.GUI_MIN_LEVEL`，动态级别（`level` 变量 / 条件表达式）按
  「可能达到 INFO」处理，必须登记；
- `group_id=None` 显式传参一律红（写了关键字就是绕开归属，不接受登记豁免）；
- 经「有组走组」包装（`_tlog` / `_mlog` / `_clog` / `_lg` / `_run_group`）的调用
  不在此表逐条登记——包装器自身的无组回退是登记项。

本模块只做静态判定与登记数据；测试与断言在 `tests/test_log_attribution.py`。
"""
from __future__ import annotations

import ast
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from maaracing_master.core.logger import Logger

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "maaracing_master"

# 内容类别：阶段边界 / 状态变化 / 跨切面。`pending_migration` 是 S0 的过渡类别，
# 定界完成即清零，登记表里出现它即红。
CLASSES = ("phase", "state", "cross")
PENDING = "pending_migration"
ATTRIBUTIONS = ("cross", "wrapper", "migrated")

# 日志中「组」只由业务层开：controller 运行生命周期 + 插件 session/phase。
# `LogGroupHost._open_grp` 是插件侧开卡的**唯一实现点**（2026-12-14 起四个插件共用），
# 它自己不决定开不开卡——调用它的插件才是业务层；core 自身仍然不开业务组。
ALLOWED_CORE_GROUP_CALLERS = {
    ("core/controller.py", "_run_group"),
    ("core/logger.py", "LogGroupHost._open_grp"),
}


def rel_path(path: str | Path) -> str:
    """仓库相对 posix 路径（从仓库根解析，不依赖 cwd）。"""
    p = Path(path)
    try:
        return p.resolve().relative_to(REPO).as_posix()
    except ValueError:
        return p.as_posix()


@dataclass(frozen=True)
class CallSite:
    file: str
    func: str
    template: str
    level: str
    group: str          # "group" | "none" | "missing"
    in_loop: bool

    @property
    def key(self) -> tuple:
        return (self.file, self.func, self.template, self.level)


@dataclass(frozen=True)
class LogSite:
    file: str
    func: str
    template: str
    level: str
    klass: str
    attribution: str
    reason: str

    @property
    def key(self) -> tuple:
        return (self.file, self.func, self.template, self.level)


def _level_of(call: ast.Call) -> str:
    node = None
    if len(call.args) >= 2:
        node = call.args[1]
    for kw in call.keywords:
        if kw.arg == "level":
            node = kw.value
    if node is None:
        return "INFO"
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return "<dynamic>"


def _template_of(call: ast.Call) -> str:
    if not call.args:
        return "<dynamic>"
    node = call.args[0]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        out = []
        for part in node.values:
            if isinstance(part, ast.Constant):
                out.append(str(part.value))
            else:
                out.append("{}")
        return "".join(out)
    return "<dynamic>"


def _group_of(call: ast.Call) -> str:
    for kw in call.keywords:
        if kw.arg != "group_id":
            continue
        if isinstance(kw.value, ast.Constant) and kw.value.value is None:
            return "none"
        return "group"
    return "missing"


def _qualified_name(node: ast.AST, parents: dict) -> str:
    names = []
    cur = node
    while cur is not None:
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.append(cur.name)
        elif isinstance(cur, ast.ClassDef):
            names.append(cur.name)
        cur = parents.get(id(cur))
    return ".".join(reversed(names)) or "<module>"


def _in_loop(node: ast.AST, parents: dict) -> bool:
    cur = parents.get(id(node))
    while cur is not None and not isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if isinstance(cur, (ast.For, ast.AsyncFor, ast.While)):
            return True
        cur = parents.get(id(cur))
    return False


def _logger_bindings(tree: ast.AST) -> tuple[set[str], set[str]]:
    """返回 (logger 名集合, logger.log 别名集合)。

    覆盖 `lg = logger`、`log = logger.log` 以及它们的传递赋值；另有共用件形态
    `lg = self._logger()`（`core/logger.py::LogGroupHost` 的日志出口解析器，插件测试会
    替换本模块的 `logger` 别名，故不能直接引用 core 单例）。不追踪跨模块重导出
    （本仓没有这种形态，出现时扫描会因「不是 Name.log」而漏，测试的注入矩阵会报警）。
    """
    loggers = {"logger"}
    aliases: set[str] = set()
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if not isinstance(target, ast.Name):
                    continue
                value = node.value
                if isinstance(value, ast.Attribute) and value.attr == "log" \
                        and isinstance(value.value, ast.Name) \
                        and value.value.id in loggers:
                    if target.id not in aliases:
                        aliases.add(target.id)
                        changed = True
                elif isinstance(value, ast.Name) and value.id in loggers:
                    if target.id not in loggers:
                        loggers.add(target.id)
                        changed = True
                elif isinstance(value, ast.Call) \
                        and isinstance(value.func, ast.Attribute) \
                        and value.func.attr == "_logger":
                    # 共用件形态：`lg = self._logger()`——日志出口是本模块别名。
                    if target.id not in loggers:
                        loggers.add(target.id)
                        changed = True
    return loggers, aliases


def iter_calls(path: Path) -> list[CallSite]:
    """解析单个文件，返回全部直接日志调用点（含 DEBUG 与已归组，由调用方筛选）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parents: dict = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    loggers, aliases = _logger_bindings(tree)
    out: list[CallSite] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        is_log = False
        if isinstance(func, ast.Attribute) and func.attr == "log" \
                and isinstance(func.value, ast.Name):
            name = func.value.id
            if name in loggers or name in aliases:
                is_log = True
        elif isinstance(func, ast.Name) and func.id in aliases:
            is_log = True
        if not is_log:
            continue
        out.append(CallSite(
            file=rel_path(path),
            func=_qualified_name(node, parents),
            template=_template_of(node),
            level=_level_of(node),
            group=_group_of(node),
            in_loop=_in_loop(node, parents),
        ))
    return out


def scan_package(root: Path = PACKAGE) -> list[CallSite]:
    """按目录发现（插件增删自动伸缩），不依赖 cwd。

    归档区（`_archive/`）不是活跃树：已退役插件冻结，不参与日志归属门禁。
    """
    out: list[CallSite] = []
    for path in sorted(Path(root).rglob("*.py")):
        if "_archive" in path.parts:
            continue
        out.extend(iter_calls(path))
    return out


def needs_registration(site: CallSite) -> bool:
    """N1 的范围：INFO 及以上、未显式带组。动态级别按可能 ≥ INFO 处理。"""
    if site.group == "group":
        return False
    if site.level == "<dynamic>":
        return True
    return Logger.LEVELS.get(site.level, 2) >= Logger.LEVELS[Logger.GUI_MIN_LEVEL]


def registry_keys(sites) -> Counter:
    return Counter(s.key for s in sites)


def compile_template(template: str) -> re.Pattern:
    parts = [re.escape(p) for p in template.split("{}")]
    return re.compile(".*".join(parts))


def runtime_violations(records) -> list[str]:
    """运行时兜底：INFO+ 且 group_id=None 的记录必须落在登记模板上。

    记录本身不含调用点（热路径不做帧捕获），故运行时身份是「级别 + 消息模板」；
    模板歧义由静态锁的（级别, 模板）唯一性拦截。动态模板站点无法做运行时匹配，
    由静态锁负责。
    """
    literal = [(s, compile_template(s.template)) for s in SITES
               if s.template != "<dynamic>"]
    dynamic_levels = {s.level for s in SITES if s.template == "<dynamic>"}
    out = []
    for rec in records:
        if rec.get("event_type") not in (None, "log"):
            continue
        if rec.get("group_id") is not None:
            continue
        level = rec.get("level") or "INFO"
        if Logger.LEVELS.get(level, 2) < Logger.LEVELS[Logger.GUI_MIN_LEVEL]:
            continue
        if level in dynamic_levels and not any(
                s.level == level and s.template != "<dynamic>" for s in SITES):
            continue
        msg = rec.get("message") or ""
        if not any(s.level == level and rx.fullmatch(msg) for s, rx in literal):
            out.append(f"{level} {msg[:60]}")
    return out


# ---------------------------------------------------------------------------
#  站点登记处
# ---------------------------------------------------------------------------
# 每条 = (文件, 限定函数, 消息模板, 级别, 内容类别, 归属, 理由)。
# 归属：cross=真的没有归属可挂的跨切面事件；wrapper=「有组走组」包装器的无组回退；
# migrated=已迁流水（必须同时登记到 TRACE_MIGRATIONS 的去向）。逐帧站点降级为
# 「首次可见、其后 DEBUG」的，仍按 cross 登记并在理由里写明降级去向。
# 理由必须写清「为什么这行无组仍属状态/跨切面」，不能只写"有意无组"。

def _s(file, func, template, level, klass, attribution, reason) -> LogSite:
    if not file.startswith("maaracing_master/"):
        file = "maaracing_master/" + file
    return LogSite(file=file, func=func, template=template, level=level,
                   klass=klass, attribution=attribution, reason=reason)


SITES: list[LogSite] = [
    # ---- core/clicker.py ----

    # ---- core/covers.py ----
    _s('core/covers.py', '_declared_file', '[covers] {}: COVER 应为字符串，已忽略: {}', 'WARNING', 'state', 'cross', '封面声明非法属插件配置错误：WARNING 不静默但封面是装饰、不阻断模块；解析在 RPC 线程，无业务组可挂。'),
    _s('core/covers.py', '_declared_file', '[covers] {}: COVER 必须是 resources/ 内的相对路径，已忽略: {}', 'WARNING', 'state', 'cross', '封面声明越界（绝对路径 / ..）：WARNING 不静默并拒绝解析，避免读到插件目录外的文件；解析在 RPC 线程，无业务组可挂。'),
    _s('core/covers.py', '_declared_file', '[covers] {}: 封面文件不存在，回落默认封面: {}', 'WARNING', 'state', 'cross', '声明了封面但文件丢失：降级到通用默认封面，WARNING 让「图没打进包」可见；解析在 RPC 线程，无业务组可挂。'),

    # ---- core/game_process.py ----
    _s('core/game_process.py', 'close_game', '[game] 按窗口关闭失败，改按进程名兜底: {}', 'WARNING', 'state', 'cross', '关闭降级路径：按窗口失败改按进程名，WARNING 不静默；工具函数无组上下文。'),

    # ---- core/controller.py ----
    _s('core/controller.py', '_NullGroup.log', '<dynamic>', '<dynamic>', 'state', 'wrapper', '「有组走组」包装器的无组回退：测试桩/未开组路径才走到这里，归属与内容由调用方决定。'),
    _s('core/controller.py', '_run_group', '<dynamic>', 'INFO', 'state', 'wrapper', '「有组走组」包装器的无组回退：测试桩/未开组路径才走到这里，归属与内容由调用方决定。'),
    _s('core/controller.py', '_clog', '<dynamic>', '<dynamic>', 'state', 'wrapper', '「有组走组」包装器的无组回退：测试桩/未开组路径才走到这里，归属与内容由调用方决定。'),
    _s('core/controller.py', 'MaaRacingMasterController.set_emergency_stop', '紧急停止快捷键已启用：同时按下任意 2 个及以上按键将立即停止逻辑', 'INFO', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/controller.py', 'MaaRacingMasterController.start_module', '模块执行异常: {}', 'ERROR', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/controller.py', 'MaaRacingMasterController.stop', '停止模块异常: {}', 'ERROR', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/controller.py', 'MaaRacingMasterController._emergency_stop_loop', '紧急停止：检测到同时按下 ≥2 个按键，立即停止逻辑', 'ERROR', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/controller.py', 'MaaRacingMasterController.begin_run', '切到游戏前台失败（Windows 前台锁定）——逻辑继续运行，点击需游戏在前台', 'WARNING', 'state', 'cross', '运行边界的前台准备被系统拒绝：可恢复降级，不阻断本轮；日志发生在生命周期组开启之前，无业务组可挂。'),

    # ---- core/gamepad_cursor.py ----
    _s('core/gamepad_cursor.py', 'GamepadClicker.watchdog', '[手柄导航] 任务槽已占用 {}s（{}，导航仍在推进：{}s 前更新过进度）——期间点击与避让都会被跳过', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/gamepad_cursor.py', 'GamepadClicker.watchdog', '[手柄导航] 导航线程已退出但任务仍在（{}）——槽已回收，线程重启{}；该次点击未获确认，由提交方下帧重试', 'ERROR', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/gamepad_cursor.py', 'GamepadClicker.watchdog', '[手柄导航] 导航进度停滞 {}s（{}，进度阶段={} seq={}）——判定导航卡住，取消本次任务（提交方下帧重试）', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/gamepad_cursor.py', 'GamepadClicker.watchdog', '[手柄导航] 任务槽占用 {}s 超过硬上限 {}s（{}）——判定导航空耗，取消本次任务（提交方下帧重试）', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/gamepad_cursor.py', 'GamepadClicker._nav_loop', '[手柄导航] 结果槽未消费即被覆盖（协议违例）：丢弃本次导航结果，保留待消费结果交主链路（槽已释放）', 'ERROR', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),

    # ---- core/ocr.py ----
    _s('core/ocr.py', '_pin_to_p_cores', '[OCR] CPU 亲和性未生效({})——E-core 漂移防护缺位，OCR 尾部耗时可能偏高', 'WARNING', 'cross', 'cross', '初始化/加载期判定：业务组尚未开启，属跨切面。'),
    _s('core/ocr.py', 'RapidOcrEngine._get_engine', '[OCR] RapidOCR 加载失败({})，OCR 已禁用', 'WARNING', 'cross', 'cross', '初始化/加载期判定：业务组尚未开启，属跨切面。'),
    _s('core/ocr.py', 'RapidOcrEngine._get_block_engine', '[OCR] 整帧检测引擎加载失败({})，位置未知时的文字兜底已禁用', 'WARNING', 'cross', 'cross', '初始化/加载期判定：业务组尚未开启，属跨切面。'),

    # ---- core/perf_contract.py ----
    _s('core/perf_contract.py', 'rows_for', '[perf] {} 契约版本 {} 不认识（期望 {}），领域面整体不显示', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/perf_contract.py', 'rows_for', '[perf] {} 声明行 {} 被拒：{}', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),

    # ---- core/perf_sampler.py ----
    _s('core/perf_sampler.py', 'PerfSampler._warn_slow_domain', '[perf] 领域行取值耗时 {}ms（阈值 {}ms）：模块取值口应纯读、常数时间', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/perf_sampler.py', 'PerfSampler.on_session_closing', '[perf] 线程标签声明未兑现（整场没匹配到线程）：{}', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),

    # ---- core/pipeline_logger.py ----
    _s('core/pipeline_logger.py', 'PipelineLogger.on_node_action', '[Pipeline] {} → 动作❌失败', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),

    # ---- core/registry.py ----
    _s('core/registry.py', '_parse_validity', '[registry] 插件 {}: {}，按未声明处理', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/registry.py', '_register_entry', '[registry] 插件 {}: {} 非 ActivityModule 子类，跳过', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/registry.py', '_discover_plugins', '[registry] 用户插件 {} 包初始化失败，跳过: {}', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/registry.py', '_register_entry', '[registry] 插件 {} 加载失败，跳过: {}', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/registry.py', '_register_entry', '[registry] 插件 {} 与{}同 ID（{}），以先注册者为准，跳过', 'WARNING', 'state', 'cross', '双根同 ID 冲突的可见提示：点名先注册者（内置或另一份用户插件），后到副本跳过；发生在组外线程，无归属可挂。'),
    _s('core/registry.py', '_register_entry', '[registry] 插件 {} 与内置步骤同 ID（{}），跳过', 'WARNING', 'state', 'cross', '插件与内置步骤共用任务 id 空间：注册期拒绝，避免配置归一和执行落到错误实现。'),
    _s('core/registry.py', '_register_entry', '[registry] 插件 {}: 类 ID {} 与 manifest.ID {} 不一致，运行身份以 manifest.ID 为准', 'WARNING', 'state', 'cross', '历史插件诊断：类属性可保留旧值，但宿主身份统一取 manifest.ID。'),
    _s('core/registry.py', '_register_entry', '[registry] 插件 {}: 声明了配置面 {} 但未实现 set_module_config，拒绝注册（配置无法注入）', 'WARNING', 'state', 'cross', '声明了配置面却没有注入入口：注册期拒绝，避免面板改动静默失效；发生在组外线程，无归属可挂。'),

    # ---- core/sidecar.py ----
    # set_run_queue 的任务列表回显已降为 DEBUG（面板降噪，见 test_panel_noise_lines_are_file_only）。
    _s('core/sidecar.py', 'SidecarService.set_registry_optimization', '注册表优化项 {} {}（{}={}）', 'INFO', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.set_debug_mode', '调试截图模式: {}', 'INFO', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.set_file_logging', '日志记录(写盘): {}', 'INFO', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.set_peep', 'PEEP 实时预览: {}', 'INFO', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.set_click_mode', '点击方式: {}', 'INFO', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.set_intent_mode', '仅显示意图: {}', 'INFO', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.set_mute_game', '运行时静音游戏: {}', 'INFO', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.set_boost_priority', '性能优先({}): {}', '<dynamic>', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService._send_event_best_effort', '[sidecar] 事件发送失败（已忽略）: {}', 'WARNING', 'state', 'cross', '壳侧已断开时的降级路径：WARNING 让「事件没送到」可见但不上抛；收尾线程无业务组可挂。'),
    _s('core/sidecar.py', 'SidecarService._migrate_legacy_shutdown', '<dynamic>', 'INFO', 'cross', 'cross', '启动期一次性迁移回显：旧「运行结束后」开关折成任务步骤，发生在构造阶段、无业务组。'),
    _s('core/sidecar.py', 'SidecarService._restore_profile', '历史点击方式 gamepad 已下线，自动迁移为 bg_winpos', 'INFO', 'cross', 'cross', '启动期一次性迁移回显：旧「后台(手柄)」点击方式折成 bg_winpos，发生在偏好恢复阶段、无业务组。'),
    _s('core/sidecar.py', '_save_profile', '[sidecar] 偏好落盘失败: {}', 'WARNING', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', '_normalize_module_config', '[模块配置] {} 配置归一失败，按原样继续: {}', 'WARNING', 'cross', 'cross', '配置面演进的降级回显：发生在启动回填/RPC 请求线程，无业务组。'),
    _s('core/sidecar.py', '_normalize_effective_config', '[模块配置] {} 有效配置归一失败，按原样继续: {}', 'WARNING', 'cross', 'cross', '配置面演进的降级回显：发生在启动回填/RPC 请求线程，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.set_start_from', '断点模式: {} 将从「{}」开始运行', 'INFO', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.start', '断点模式: 从 {} 开始运行', 'INFO', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService._check_sampler_stall', '[perf] 采样器已 {}s 未更新（采样线程可能卡死），面板数字为陈旧值', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/sidecar.py', 'SidecarService.set_registry_optimization', '注册表优化项 {} {}（protocol_command={}）', 'INFO', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.set_registry_optimization', '注册表优化项 {} {}（标记 {}={}）', 'INFO', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService._dispatch', 'sidecar dispatch 异常: {}', 'ERROR', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/sidecar.py', 'SidecarService._check_sampler_stall', '[perf] 采样器恢复更新', 'INFO', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/sidecar.py', 'SidecarService.set_registry_optimization', '[sidecar] 数值优化项 {} 写入失败: {}', 'WARNING', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService._make_perf_reader.read', '[perf] 模块返回了未声明的键 {}，已丢弃', 'WARNING', 'cross', 'cross', '常驻 worker/回调线程的跨切面事件：无稳定业务组可挂。'),
    _s('core/sidecar.py', 'SidecarService.set_registry_optimization', '[sidecar] 协议优化项 {} 写入失败: {}', 'WARNING', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.set_registry_optimization', '[sidecar] 标记优化项 {} 写入失败: {}', 'WARNING', 'cross', 'cross', 'RPC 设置回显/派发异常：GUI 请求线程的跨切面事件，无业务组。'),
    _s('core/sidecar.py', 'SidecarService._worker_main', '运行异常: {}', 'ERROR', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/sidecar.py', 'SidecarService.close', '[sidecar] 关闭时模块 worker 在 {}s 内未退出，按有界排空继续收尾（未收尾组记 incomplete）', 'WARNING', 'state', 'cross', '关闭排空超时的跨切面告警：关闭路径无业务组可挂；必须在关日志器前留下故障原因。'),
    _s('core/sidecar.py', 'SidecarService.close', '[sidecar] 关闭时资产安装未在有界等待内退出，按有界排空继续收尾', 'WARNING', 'state', 'cross', '关闭时安装 worker 未收尾的跨切面告警：关闭路径无业务组可挂；须在关日志器前留下原因。'),
    _s('core/sidecar.py', 'SidecarService.get_module_dashboard', '[dashboard] {}: {}', 'WARNING', 'cross', 'cross', 'GUI 数据看板读侧的跨切面事件（RPC 请求线程），无业务组。'),
    _s('core/sidecar.py', 'SidecarService._attach_config_meta', '[模块配置] {} 选项枚举失败: {}', 'WARNING', 'cross', 'cross', 'GUI 配置读取侧的跨切面事件（RPC 请求线程），无业务组。'),
    _s('core/sidecar.py', 'SidecarService._note_config_meta', '<dynamic>', 'WARNING', 'cross', 'cross', '配置派生问题（表单契约/摘要/状态）的去重告警：RPC 请求线程，无业务组。'),
    _s('core/sidecar.py', '_apply_framework_policy', '框架落盘策略写入失败，框架按既有配置运行', 'WARNING', 'state', 'cross', '启动期框架策略写入失败的可恢复降级：发生在启动路径、无业务组可挂；WARNING 不静默。'),
    _s('core/sidecar.py', '_apply_framework_policy', '框架日志备份清理：删除 {} 个文件，释放 {}MB', 'INFO', 'cross', 'cross', '启动期框架日志清理的回显：发生在启动路径、无业务组可挂。'),
    _s('core/sidecar.py', 'SidecarService.install_asset_status', '[资产安装] {} 可用性查询失败，按无需安装处理: {}', 'WARNING', 'state', 'cross', '资产可用性查询失败的可恢复降级：发生在安装状态 RPC 路径、无业务组可挂；按「无需安装」继续，但失败原因必须留痕。'),

    # ---- core/template_match.py ----
    _s('core/template_match.py', 'load_template', '模板不存在: {}.png/.jpg（搜索 {} 个目录）', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),

    # ---- core/wgcap.py ----
    _s('core/wgcap.py', 'WgcCapture.start.on_closed', 'WGC 捕获窗口已关闭', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/wgcap.py', 'WgcCapture._compute_client_rect', 'WGC 客户区裁剪计算失败（整窗采集兜底）: {}', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/wgcap.py', 'WgcCapture._on_frame', 'WGC 帧处理异常（累计 {}）: {}', '<dynamic>', 'cross', 'cross', '逐帧重复已降级：首次 WARNING/ERROR，其后 DEBUG（文件仍全量，面板不刷屏）。'),
    _s('core/wgcap.py', 'WgcCapture._crop_client', 'WGC 客户区裁剪越界 offset={} size={} frame={}x{}（整窗下传）', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),

    # ---- core/window_utils.py ----
    _s('core/window_utils.py', 'verify_frame_client', '[坐标] 截图帧尺寸({}x{}) ≠ 客户区物理尺寸({}x{})，归一化→屏幕映射可能偏移（本链路应 1:1）', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),
    _s('core/window_utils.py', 'bg_click_window_pos', '[后台点击] 游戏窗口已最小化，跳过移窗口点击', 'WARNING', 'state', 'cross', '后台点击护栏：几何状态不允许瞬移窗口，跳过本轮点击；工具层无组可挂。'),
    _s('core/window_utils.py', 'bg_click_window_pos', '[后台点击] 游戏窗口处于最大化状态，跳过移窗口点击', 'WARNING', 'state', 'cross', '后台点击护栏：最大化几何不可移动，跳过本轮点击；工具层无组可挂。'),
    _s('core/window_utils.py', 'bg_click_window_pos', '[后台点击] 鼠标位于副屏或跨屏交界处，已拦截移窗口点击（多屏用户建议改用「鼠标动、游戏不动」）', 'WARNING', 'state', 'cross', '后台点击护栏：跨屏瞬移有异构 DPI 风险，拦截并提示替代方式；工具层无组可挂。'),
    _s('core/window_utils.py', 'find_game_hwnd._lg', '<dynamic>', '<dynamic>', 'state', 'wrapper', '「有组走组」包装器的无组回退：测试桩/未开组路径才走到这里，归属与内容由调用方决定。'),
    _s('core/window_utils.py', 'resize_game_window_720p._lg', '<dynamic>', '<dynamic>', 'state', 'wrapper', '「有组走组」包装器的无组回退：未接组时回落散行，调用方决定内容。'),

    # ---- core/hall_return.py ----
    _s('core/hall_return.py', 'return_to_hall', '[退大厅] 取不到退出控件规格（导航图没装启动链 bundle？），本轮不点任何控件', 'WARNING', 'state', 'cross', '装配缺口：调用方的图没装启动链 bundle 时崩溃层无控件可用，属需要人修装配的可恢复降级；发生在恢复路径，无稳定业务组可挂。'),

    # ---- core/nav_graph.py ----
    _s('core/nav_graph.py', '_post_pipeline_merged._lg', '<dynamic>', '<dynamic>', 'state', 'wrapper', '「有组走组」包装器的无组回退：启动段未接组时回落散行。'),
    _s('core/nav_graph.py', 'NavGraph._log', '<dynamic>', '<dynamic>', 'state', 'wrapper', '「有组走组」包装器的无组回退：图未被插件接组时（测试/独立使用）回落散行。'),
    _s('core/nav_graph.py', 'WgcapController.screencap', '[跳转图] 画面已 {}ms 无更新（加载页/后台暂停），继续使用最后一帧', 'WARNING', 'state', 'cross', '框架截图回调无业务组号；复用缓存帧时以 capture_stale 标记可恢复告警，保留原始记录。'),

    # ---- core/yolo_detector.py ----
    # __init__ 的设备/缓存加载判定已降为 DEBUG（面板降噪，见 test_panel_noise_lines_are_file_only）。
    _s('core/yolo_detector.py', 'YOLODetector.__init__', 'DirectML 会话创建失败，回退 CPU：{}', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；回退原因必须与设备不可用区分，发生在加载期、无业务组。'),
    _s('core/yolo_detector.py', 'YOLODetector.__call__', '模型输出类别维 {} ≠ 声明类别数 {}，请核对 classes 参数', 'WARNING', 'state', 'cross', '状态跃迁/可恢复降级：WARNING 不静默；发生在组外线程，无归属可挂。'),

    # ---- plugins/infinite_drive/driving.py ----
    # 车道线驾驶逐拍求值，不持有业务组句柄：降级告警按跨切面登记，
    # 不塞组（组边界由流程层 module.py 声明）。
    _s('plugins/infinite_drive/driving.py', 'LaneDrive.__init__', '[无限驾驶] 街车模型不可用，本次只保持车道：{}', 'WARNING', 'state', 'cross', '驾驶策略构造时的模型降级提示，供玩家确认本轮可用的驾驶行为。'),
    _s('plugins/infinite_drive/driving.py', 'LaneDrive.start', '[无限驾驶] {}', 'WARNING', 'state', 'cross', '线观测启动降级提示（文字来自观测 note）：策略对象无业务组可挂；WARNING 不静默，驱动层缺位必须让用户知道。'),

    # ---- plugins/infinite_drive/gpu_probe.py ----
    _s('plugins/infinite_drive/gpu_probe.py', 'GpuProbe._dump_scene', '[GpuProbe] 停顿抓拍失败: {}', 'WARNING', 'cross', 'cross', '常驻 daemon 取证线程的跨切面事件：无稳定业务组可挂；抓拍失败不阻断采样主路。'),

    # ---- plugins/infinite_drive/hud.py ----
    _s('plugins/infinite_drive/hud.py', 'HudObserver._write_meta', '[极速狂飙] HUD meta 写入失败: {}', 'WARNING', 'cross', 'cross', '常驻 worker/回调线程的跨切面事件：无稳定业务组可挂。'),
    _s('plugins/infinite_drive/hud.py', 'HudObserver._write_worker', '[极速狂飙] HUD 落盘失败（累计 {}）: {}', '<dynamic>', 'cross', 'cross', '逐帧重复已降级：首次 WARNING/ERROR，其后 DEBUG（文件仍全量，面板不刷屏）。'),

    # ---- plugins/infinite_drive/module.py ----
    # 阶段日志经 _tlog 归当前业务组（开组点见模块内线性组链），不再逐条裸登记；
    # 只留组外前提判定、录制旁路两类无归属站点与任务级开组的包装器回退。
    # （轮次组的 _tlog/_open_grp/_end_grp 已于 2026-12-14 收进 core/logger.py 的
    #   LogGroupHost；infinite_drive 仍保留自己的 _open_grp 覆盖，见下。）
    _s('plugins/infinite_drive/module.py', 'InfiniteDriveModule._open_grp', '<dynamic>', 'INFO', 'state', 'wrapper', 'logger 无 group()（测试桩）时的 legacy 单行回退：轮次开组动作降级为普通日志，内容与归属由调用方决定。'),
    _s('plugins/infinite_drive/module.py', 'InfiniteDriveModule._open_task_grp', '[极速狂飙] 任务', 'INFO', 'state', 'wrapper', 'logger 无 group()（测试桩）时的 legacy 单行回退：任务级开组动作降级为普通日志，内容与归属由调用方决定。'),
    _s('plugins/infinite_drive/module.py', 'InfiniteDriveModule.start', '[极速狂飙] 窗口连接失败，模块终止', 'ERROR', 'cross', 'cross', '启动前提判定先于模块业务组开启：无归属可挂；失败即终止，必须留在面板上。'),
    _s('plugins/infinite_drive/module.py', 'InfiniteDriveModule.start', '[极速狂飙] 游戏窗口不是 16:9（模板与 ROI 按 720p 设计），模块终止', 'ERROR', 'cross', 'cross', '启动前提判定先于模块业务组开启：无归属可挂；失败即终止，必须留在面板上。'),
    _s('plugins/infinite_drive/module.py', 'InfiniteDriveModule.start', '[极速狂飙] 资源加载失败，模块终止', 'ERROR', 'cross', 'cross', '首轮前的启动故障：任务级卡虽已开，但故障原因按口径落「其他日志」自动展开，不进 L1 卡体；无归属可挂。'),
    _s('plugins/infinite_drive/module.py', 'InfiniteDriveModule.start', '[极速狂飙] 自动驾驶启动失败，请检查模型包：{}', 'ERROR', 'cross', 'cross', '首轮前的启动故障：任务级卡虽已开，但故障原因按口径落「其他日志」自动展开，不进 L1 卡体；无归属可挂。'),
    _s('plugins/infinite_drive/module.py', 'InfiniteDriveModule._begin_recording', '[极速狂飙] 全程录制开启 → {}', 'INFO', 'state', 'cross', '录制旁路开启的回显：录制器不挂业务组，无归属可挂。'),
    _s('plugins/infinite_drive/module.py', 'InfiniteDriveModule._begin_recording', '[极速狂飙] 会话目录 {} 已存在，改写到 {}', 'WARNING', 'state', 'cross', '会话目录撞名改写的状态事件：录制旁路，无业务组可挂。'),
    _s('plugins/infinite_drive/module.py', 'InfiniteDriveModule._begin_recording', '[极速狂飙] 录制器启动失败（本轮不录制）: {}', 'WARNING', 'state', 'cross', '录制旁路启动失败的可恢复降级：不阻断流程，但本轮没有取证须让用户知道。'),

    # ---- plugins/infinite_drive/recorder.py ----
    _s('plugins/infinite_drive/recorder.py', 'DriveRecorder._write_meta', '[极速狂飙] 录制 meta 写入失败: {}', 'WARNING', 'cross', 'cross', '常驻 worker/回调线程的跨切面事件：无稳定业务组可挂。'),
    _s('plugins/infinite_drive/recorder.py', 'DriveRecorder._frame_worker', '[极速狂飙] 录制写帧返回失败（累计 {}） seq={}', '<dynamic>', 'cross', 'cross', '逐帧重复已降级：首次 WARNING/ERROR，其后 DEBUG（文件仍全量，面板不刷屏）。'),
    _s('plugins/infinite_drive/recorder.py', 'DriveRecorder._frame_worker', '[极速狂飙] 录制写帧失败（累计 {}） seq={}: {}', '<dynamic>', 'cross', 'cross', '逐帧重复已降级：首次 WARNING/ERROR，其后 DEBUG（文件仍全量，面板不刷屏）。'),

    # ---- plugins/motorcade/module.py ----
    # 流程日志经 _tlog 归当前业务组（单 dwell 图，一组到底）；只留组外前提判定
    # 两类无归属站点（包装器回退已收进 core/logger.py 的 LogGroupHost）。
    _s('plugins/motorcade/module.py', 'MotorcadeModule.start', '[车队经营] 窗口连接失败，模块终止', 'ERROR', 'cross', 'cross', '启动前提判定先于模块业务组开启：无归属可挂；失败即终止，必须留在面板上。'),
    _s('plugins/motorcade/module.py', 'MotorcadeModule.start', '[车队经营] 游戏窗口不是 16:9（模板与 ROI 按 720p 设计），模块终止', 'ERROR', 'cross', 'cross', '启动前提判定先于模块业务组开启：无归属可挂；失败即终止，必须留在面板上。'),

    # ---- plugins/manager_daily/module.py ----
    # 正文全部走 _tlog 归业务卡；这里只剩开组前的启动前提判定（包装器回退已收进
    # core/logger.py 的 LogGroupHost）。
    _s('plugins/manager_daily/module.py', 'ManagerDailyModule.start', '[车队经理日常] 窗口连接失败，模块终止', 'ERROR', 'cross', 'cross', '启动前提判定先于模块业务组开启：无归属可挂；失败即终止，必须留在面板上。'),
    _s('plugins/manager_daily/module.py', 'ManagerDailyModule.start', '[车队经理日常] 游戏窗口不是 16:9（模板与 ROI 按 720p 设计），模块终止', 'ERROR', 'cross', 'cross', '启动前提判定先于模块业务组开启：无归属可挂；失败即终止，必须留在面板上。'),

    # ---- plugins/daily_claim/module.py ----
    # 开局即开卡、正文全走 _tlog；包装器回退已收进 core/logger.py 的 LogGroupHost。
    _s('plugins/daily_claim/module.py', 'DailyClaimModule.start', '[每日奖励领取] 窗口连接失败，模块终止', 'ERROR', 'cross', 'cross', '启动前提判定先于模块业务组开启：无归属可挂；失败即终止，必须留在面板上。'),
    _s('plugins/daily_claim/module.py', 'DailyClaimModule.start', '[每日奖励领取] 游戏窗口不是 16:9（模板与 ROI 按 720p 设计），模块终止', 'ERROR', 'cross', 'cross', '启动前提判定先于模块业务组开启：无归属可挂；失败即终止，必须留在面板上。'),

    # ---- core/logger.py（插件业务卡共用件 LogGroupHost） ----
    # 四个插件（daily_claim / manager_daily / motorcade / infinite_drive）的「开卡 / 写卡 /
    # 收卡 / 组号同步」薄方法 2026-12-14 收进一处：原先 8 条逐字相同的站点（每个插件
    # _tlog + _open_grp 各一条）在这里各并成一条。归属与内容仍由调用方决定。
    _s('core/logger.py', 'LogGroupHost._tlog', '<dynamic>', '<dynamic>', 'state', 'wrapper', '「有组走组」共用件的无组回退（四个插件共用）：测试桩/组外前提判定才走到这里，归属与内容由调用方决定。'),
    _s('core/logger.py', 'LogGroupHost._open_grp', '<dynamic>', 'INFO', 'state', 'wrapper', '日志别名无 group()（测试桩）时的 legacy 单行回退：开卡动作降级为普通日志，内容与归属由调用方决定。'),

    # ---- 成就机制（core/achievement.py · core/registry.py · core/sidecar.py） ----
    # 成就整体是旁路功能：不挂业务组、失败只降级（契约 I1），工作线程是 sidecar 启动期
    # 与 RPC 线程，稳定业务组不存在。
    _s('core/achievement.py', 'register_core_catalog', '[achievement] core 成就目录不可用（{}）: {}', 'WARNING', 'state', 'cross', 'core 成就目录在 sidecar 初始化期加载，先于任何业务组；文件缺失/损坏只降级为无核心成就，不阻断启动。'),
    _s('core/achievement.py', 'register_core_catalog', '[achievement] core 成就: {}', 'WARNING', 'state', 'cross', 'catalog 逐条校验问题回显（启动期、无业务组）：非法条目丢弃但不静默，否则成就莫名不弹无从排查。'),
    _s('core/achievement.py', 'register_core_catalog', '[achievement] core 成就目录校验失败，跳过', 'WARNING', 'state', 'cross', '整份目录不可用（schema 版本不符等）：降级为无核心成就，启动期无业务组可挂。'),
    _s('core/achievement.py', 'AchievementEngine._load_state', '[achievement] 存档损坏，重建为空: {}', 'WARNING', 'state', 'cross', '存档解析失败按空态重建：引擎构造期读取，无业务组；WARNING 让用户知道进度被重建。'),
    _s('core/achievement.py', 'AchievementEngine._load_state', '[achievement] 存档形状非法，重建为空', 'WARNING', 'state', 'cross', '存档顶层不是对象：同属构造期降级路径，无业务组可挂。'),
    _s('core/achievement.py', 'AchievementEngine._load_state', '[achievement] 存档版本 {} 高于支持 {}，保留原文件停写', 'WARNING', 'state', 'cross', '降级保护（高版本存档）：只读冻结、不改运行结局，构造期无业务组；这条必须可见，否则用户以为进度丢了。'),
    _s('core/achievement.py', 'AchievementEngine.__init__', '[achievement] 加载期补偿存档失败（未提交）: {}', 'WARNING', 'state', 'cross', '构造期补偿（补缺解锁/元成就）落盘失败：不提交、不上抛，成就旁路故障，无业务组。'),
    _s('core/achievement.py', 'AchievementEngine.reload_from_disk', '[achievement] 重载补偿存档失败（未提交）: {}', 'WARNING', 'state', 'cross', '重载路径与启动同源，RPC/初始化线程、无业务组；补偿失败整体不提交。'),
    _s('core/achievement.py', 'AchievementEngine._preserve_corrupt_store', '[achievement] 存档损坏（{}）但无法留备份，转只读: {}', 'WARNING', 'state', 'cross', '损坏档留证失败即停写：状态变化而非阶段；构造/重载期无业务组，原文件必须保持不动。'),
    _s('core/achievement.py', 'AchievementEngine._preserve_corrupt_store', '[achievement] 存档损坏（{}），原文件已备份为 {}，随后修复', 'WARNING', 'state', 'cross', '修复前留证：循环体内按微秒时间戳重试独占创建，属状态变化；用户需要知道备份文件名。'),
    _s('core/achievement.py', 'AchievementEngine._preserve_corrupt_store', '[achievement] 存档备份命名冲突，转只读（原文件未动）', 'WARNING', 'state', 'cross', '循环体内重试耗尽后的安全降级：停写且不改原文件，无业务组。'),
    _s('core/achievement.py', 'AchievementEngine._rewrite_repaired', '[achievement] 修复后的存档写回失败（保持内存态）: {}', 'WARNING', 'state', 'cross', '修复是旁路动作，写回失败不阻断启动；内存态已规范，后续事实会重试落盘。'),
    _s('core/achievement.py', 'AchievementEngine._notify', '[achievement] 解锁回调异常 {}: {}', 'WARNING', 'state', 'cross', '通知回调在引擎锁外执行且尽力而为：失败不回灌引擎（契约 I1），工作线程无业务组。'),
    _s('core/achievement.py', '_warn_throttled', '<dynamic>', 'WARNING', 'state', 'cross', '事实处理失败的限频告警（模板由调用方给出）：跨切面旁路事件，已有 60s 限频防刷屏。'),
    _s('core/registry.py', '_register_achievements', '[registry] 插件 {}: mod_id 为成就保留命名空间，跳过成就声明', 'WARNING', 'state', 'cross', '插件扫描发生在 registry import 期，早于任何业务组；保留 mod_id 冲突只拒绝该插件的成就声明。'),
    _s('core/registry.py', '_register_achievements', '[registry] 插件 {} ACHIEVEMENTS 声明非法，跳过成就', 'WARNING', 'state', 'cross', '插件声明错误隔离（不撤销模块注册）：import 期无业务组。'),
    _s('core/registry.py', '_register_achievements', '[registry] 插件 {} ACHIEVEMENTS 须为插件内相对路径，跳过', 'WARNING', 'state', 'cross', '路径闸拒绝绝对路径：import 期、无业务组，拒绝即跳过该插件的成就。'),
    _s('core/registry.py', '_register_achievements', '[registry] 插件 {} ACHIEVEMENTS 路径越界，跳过', 'WARNING', 'state', 'cross', '路径闸拒绝穿越插件目录：import 期、无业务组。'),
    _s('core/registry.py', '_register_achievements', '[registry] 插件 {} 成就目录缺失: {}，跳过', 'WARNING', 'state', 'cross', '声明了成就目录但文件不在：import 期隔离该插件成就，不影响模块注册。'),
    _s('core/registry.py', '_register_achievements', '[registry] 插件 {} 成就: {}', 'WARNING', 'state', 'cross', 'catalog 逐条校验问题回显：import 期无业务组，非法条目丢弃但不静默。'),
    _s('core/registry.py', '_register_achievements', '[registry] 插件 {} 成就目录不可用，跳过', 'WARNING', 'state', 'cross', '整份目录不可用：import 期降级为无该插件成就，不影响模块注册。'),
    _s('core/registry.py', '_register_achievements', '[registry] 插件 {} 成就注册失败，跳过: {}', 'WARNING', 'state', 'cross', '成就注册兜底异常隔离：import 期、无业务组，失败不阻断模块注册。'),
    _s('core/sidecar.py', 'SidecarService.__init__', '[sidecar] 成就引擎初始化失败，成就功能暂不可用: {}', 'WARNING', 'state', 'cross', 'sidecar 构造期初始化旁路功能：失败降级为成就不可用，不改运行结局，无业务组。'),
    _s('core/sidecar.py', '_warn_unknown_ui_event', '[sidecar] 未知 UI 事件，已忽略: {}', 'WARNING', 'state', 'cross', 'RPC 线程上的前端输入校验回显（已 60s 限频）：前端字面量拼错时这是唯一痕迹，无业务组。'),
    _s('core/sidecar.py', 'SidecarService.export_achievements', '[achievement] 已导出成就备份: {}（{} 条）', 'INFO', 'state', 'cross', '用户主动的管理操作，RPC 线程、无业务组；导出结果需要用户可见（路径与条数）。'),
    _s('core/sidecar.py', 'SidecarService.import_achievements', '[achievement] 已导入成就备份: {}（{} 条）', 'INFO', 'state', 'cross', '用户主动的管理操作，RPC 线程、无业务组；导入源与条数需要可追溯。'),
    _s('core/sidecar.py', 'SidecarService.reset_achievements', '[achievement] 已重置成就进度: {}（{} 条）', 'INFO', 'state', 'cross', '用户主动的重置操作，RPC 线程、无业务组；清了几条要留痕（重置会撤销解锁态）。'),
]

# 迁到玩法流水的站点：key（四元组）→ (流水模块, 判别字段, 所属阶段)。
# 站点的日志行必须已移除；结构测试据此断言「每次发生都产生带判别字段的流水记录」。
# 当前审计未发现仍需从日志迁往流水的 INFO+ 站点（逐帧读数已由 trace/hud/frames
# 流水承载），故表为空；新增迁移必须连同站点一起登记。
TRACE_MIGRATIONS: dict[tuple, tuple[str, str, str]] = {}
