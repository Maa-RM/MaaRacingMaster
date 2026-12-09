# -*- coding: utf-8 -*-
"""无限驾驶活动模块：v2 持久流程状态机。

感知/几何/控制基建自 speedrush 归档搬迁；本模块接线 v2 的**持久流程**导航：
入口 → 关卡挑战 → 准备 → 选卡 → 驾驶 → 结算 → 放弃回环。弹窗驱赶两层：每回合
必现、有稳定图形锚点的（阶段2事件介绍页）用紧 ROI 模板在选卡等待循环内驱赶；
偶发、文字提示驱动的（结算奖励链「点击屏幕继续」/通行证升级等）用 core advance
OCR 文案白名单做限频兜底（等待循环与步级重发前各挂一处，词表真源在 core）。
一次性弹窗（赛季重置 / 规则教学 / 得分规则门）按裁定押后——兜底若命中其推进
文案会顺带覆盖，但不做确定性驱赶。

程序驾驶在驾驶 HUD 在位时接管虚拟手柄：直行保持零方向，自动驾驶用车头角闭环保持车道。

**提前结算**（分数达标中途退出，省时路径）：一关两阶段整关累计计分，驾驶中低频
OCR 比分（区域真源 ``pve_score``）连续超本关目标即经设置页中途退出按当前分数结算
（机制见 RULES.md §0.5）。阶段2退出落地结算页即现有结束信号，流程照常；阶段1退出
跳过选卡2与阶段2直达结算步。退出序列中途失败自动回赶（取消/继续）续驾，触发自然
重试；读数不可用只停用触发，不拖垮驾驶循环。

**恢复与关卡**：所有等页面的循环低频只读探测大厅锚点（流程外页面），命中即判本轮被
打断、立刻收步。失败收口按当前页面把流程接回去（结算页 / 准备页 / 模式页 / 大厅），
认不出页面才中止；连续恢复上限 3 次。准备页的「第N关」是关卡号唯一来源：超过目标关数
（暂固定 1）就转放弃归零，正好前进一级且在目标内才继续打——中断后被服务端推进的进度
因此自动对齐。目标分按当前关卡查表。

**结算终局**：结算页右下按钮在晋级与终局两态下图形相同，只有文案从「下一关」
变成「结束」，模板不区分、只按落点路由——晋级落下一关准备页，挑战失败或本轮
关卡跑满落活动页（模式页），游戏在此自动把进度归零，本轮结束回关卡挑战开下一轮。

**步级成功判据**：落地锚点在位即成功；点击只是让它出现的首选手段，
落地页已在位时免点。

**连刷轮数**（配置项，默认 0 = 不限）：本次运行连跑的循环数，胜负都算一轮，
刷满即正常收尾；预计用时按历史程序局结算记录的轮均间隔估出（无历史不下发），
随每次结算落库刷新。

**录制模式**（配置开关，默认关）：开启后整个流程会话落盘取证（画面 + 物理手柄
→ ``debug/infinite_drive/``），供真机验证流程与识别框落地。录制是旁路：取帧
走独立线程读 WGC 中心缓存，队列满丢帧不阻塞流程；录制失败只告警不中止流程。
录制态不要求虚拟手柄能力、不独占手柄（驾驶阶段可由用户以物理手柄驾驶）。

**debug 存图**（ctx.debug 开关，v1 口径）：**nav 与 drive 两面一起录**——UI 导航段
按 3fps 落 ``debug/<会话>/infinite_drive/nav/``（点击步、落地确认、选卡等待、
提前结算与偶发弹窗的画面证据）；程序驾驶局按阶段落 raw 原帧 + 状态叠加
（10fps，``debug/<会话>/infinite_drive/drive/<局前缀>_p<阶段>/``），与录制语料
同一套 session_layout 布局；录制语料不受此门。决策取证走驾驶 trace。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path

from maaracing_master import SOURCE_MODE
from maaracing_master.core.advance import normalize_text
from maaracing_master.core.base import ActivityContext, ActivityModule
from maaracing_master.core.builtin_steps import (
    STARTUP_HALL_NORMALIZE,
    STARTUP_HALL_NORMALIZE_S,
    STARTUP_IMAGE_DIR,
    STARTUP_PIPELINE,
)
from maaracing_master.core.hall_return import return_to_hall
from maaracing_master.core.logger import logger
from maaracing_master.core.nav_graph import PROBE_BUDGET_S, NavGraph, ProbeOutcome
from maaracing_master.core.ocr import RapidOcrEngine
from maaracing_master.core.paths import debug_dir
from maaracing_master.core.session_layout import fresh_session_dir
from maaracing_master.core.step_machine import Command, StepMachine, Verdict

from . import IMAGE_DIR, PIPELINE_DIR, dashboard_store, flow_data
from .debugview import DebugPairWriter
from .driving import DRIVE_TICK_S, LaneDrive, drive_hud_visible
from .hud import load_hud_regions, parse_int
from .manifest import ID as _PLUGIN_ID
from .recorder import DriveRecorder, make_session_dir
from .session_layout import (
    SOURCE_CONTROL,
    drive_behavior_dir,
    rebuild_drive_index,
    upsert_drive_segment,
)

# 流程表：(阶段名, 动作节点, phase)。node=None 表示非点击段：
# phase="card1"/"card2" 走选卡，"p1"/"p2" 走驾驶。
FLOW: list[tuple[str, str | None, str | None]] = [
    ("入口·比赛", "infinite_drive.点比赛", None),
    ("入口·娱乐玩法", "infinite_drive.点娱乐玩法", None),
    ("入口·极速狂飙", "infinite_drive.点极速狂飙卡片", None),
    ("关卡挑战", "infinite_drive.点关卡挑战", None),
    ("选车·首车", "infinite_drive.选车.r1", None),
    ("选车·确定", "infinite_drive.选车.r2", None),
    ("准备·开始", "infinite_drive.点开始挑战", None),
    ("卡牌·阶段1", None, "card1"),
    ("驾驶·阶段1", None, "p1"),
    ("卡牌·阶段2", None, "card2"),
    ("驾驶·阶段2", None, "p2"),
    ("结算·下一关", "infinite_drive.点下一关", None),
    ("准备·放弃", "infinite_drive.点放弃本轮", None),
    ("放弃·确认", "infinite_drive.点继续放弃", None),
]
# 循环体起点：放弃确认回模式页后，从关卡挑战再开一轮
LOOP_START_INDEX = 3

# 条件页步骤：选车页只在无预设车/预设被拒时出现；锚点不在即整步跳过
OPTIONAL_STAGES = {"选车·首车", "选车·确定"}
_CAR_SELECT_ANCHOR = "infinite_drive.__confirm.选车页"

# 每步的落地确认锚点（画面确实切到落地页的判据）。提前结算三个子步不在 FLOW 表
# （驾驶中条件触发），但走同一套步级重发，锚点同表登记。
STEP_CONFIRM: dict[str, str] = {
    "入口·比赛": "infinite_drive.__confirm.比赛页",
    "入口·娱乐玩法": "infinite_drive.__confirm.娱乐玩法页",
    "入口·极速狂飙": "infinite_drive.__confirm.模式页",
    "关卡挑战": "infinite_drive.__confirm.准备页",
    "选车·确定": "infinite_drive.__confirm.准备页",
    "准备·开始": "infinite_drive.__confirm.卡牌选择",
    "结算·下一关": "infinite_drive.__confirm.结算落地",
    "准备·放弃": "infinite_drive.__confirm.放弃确认框",
    "放弃·确认": "infinite_drive.__confirm.模式页",
    "提前结算·齿轮": "infinite_drive.__confirm.设置页",
    "提前结算·退出": "infinite_drive.__confirm.退出落地",
    "提前结算·确认": "infinite_drive.__confirm.结算页",
}

# 步级重试剂量（不含首点的重发上限 / 观察窗 / 窗内轮询）
STEP_MAX_RETRIES = 3
STEP_WINDOW_S = 2.0
STEP_POLL_S = 0.3
# 左列 tab 被展开子项顶出显示区时，点击前先滑一段把目标 tab 拉回视野；
# 只在对应入口步生效，滑不动时照常重发点击，不改变原重试上限。
# 左列滑动区须落在可滚动 tab 带、避开底部固定的「观战 / 自定义房间」；
# 另：后台消息模式的拖动与单次点击在当前真机无响应，前台模式正常。
_STEP_SLIDE_BEFORE_RETRY: dict[str, str] = {
    "入口·娱乐玩法": "infinite_drive.__boot.滑左列",
}
# 终局落点查询未取得结果时的有界重查：未知既不能判终局，也不该立刻当「还在活动内」
SETTLE_END_RECHECK_TIMES = 3
SETTLE_END_RECHECK_GAP_S = 0.3

_CARD_ANCHOR = "infinite_drive.__confirm.卡牌选择"
# 阶段2商店自动弹事件介绍页（每回合，点空白才关，盖住选卡页）：等选卡页的循环里
# 每拍先驱赶再等。检测锚点=「点击空白处关闭」提示（紧 ROI 模板，52 帧实测 1.0 分），
# 点的是右上角空白（真机帧实测全暗区，左上角是返回箭头不能碰）；动作节点自带同一
# 锚点识别，页面不在位时点击不会发出。其余一次性弹窗仍按裁定押后。
_EVENT_ANCHOR = "infinite_drive.__confirm.事件介绍"
_EVENT_DISMISS = "infinite_drive.关闭事件介绍"
# 偶发弹窗兜底（奖励链「点击屏幕继续」/通行证升级「继续」等无专模板弹窗）：OCR
# 文案白名单扫下半屏，命中推进提示就点它——core advance 机制，启动链同款，词表
# 真源在 core/advance 默认值。只在等待循环里低频调用（被挡住才扫，OCR 成本有界），
# 黑名单挡住购买类文案。
_ADVANCE_DISMISS = "infinite_drive.驱赶偶发弹窗"
ADVANCE_SWEEP_INTERVAL_S = 2.5
# 流程外页面（回大厅 = 本轮已被打断，例如中途结算请求失败）：探测直接复用
# 「点比赛」节点的识别（大厅右下角比赛按钮），只读 probe、不点不导。命中后等待
# 循环立刻收步，由失败收口按当前页面续跑——兜底只报事实，不当导航器。
_HALL_ANCHOR = "infinite_drive.点比赛"
HALL_PROBE_INTERVAL_S = 1.5
# 失败收口：连续恢复上限（一轮正常走完清零）与回到流程前的落定时间
# （服务端结算与奖励弹窗可能迟到，先停稳再清一遍再续跑）。
RESUME_MAX = 3
RESUME_SETTLE_S = 2.0
_DRIVE_END = {"p1": "infinite_drive.__confirm.驾驶1结束",
              "p2": "infinite_drive.__confirm.驾驶2结束"}
_DRIVE_DURATION = {"p1": flow_data.STAGE1_DURATION_S,
                   "p2": flow_data.STAGE2_DURATION_S}
# 驾驶阶段的阶段名（人工接管期判定用：录制轮驾驶阶段可由用户物理手柄驾驶）
_DRIVE_STAGES = frozenset({"驾驶·阶段1", "驾驶·阶段2"})
_MAX_DRIVE_FRAME_AGE_MS = 200.0
_DRIVE_HUD_GAP_S = 0.65
_DRIVE_THROTTLE = 220  # 全程直行档油门
_AUTO_DRIVE_THROTTLE = 255  # 自动驾驶固定使用扳机满量程
_CAMERA_SETTLE_S = 0.25
# 已保存的 depth 档继续指向自动转向模式。
_DRIVE_MODES = {"straight": "全程直行", "depth": "自动驾驶"}
# 连刷轮数（本次运行一共跑几轮循环，胜负都算）：0 = 不限，正整数 = 刷满即收。
_ROUND_TOTAL_DEFAULT = 0
_ROUND_TOTAL_MAX = 99

# 提前结算（分数达标中途退出，省时路径）：一关 = 阶段1+阶段2，目标分整关累计
# （真源 flow_data.PVE_STAGE_TARGETS，按准备页读出的关卡号查表），驾驶中任一阶段
# 超分即可退出立即结算。
# 触发判据 = 低频 OCR 比分连续 N 拍超目标：分数只增不减，多等两拍没有损失，
# 连续拍数挡的是单帧误读（漏读只会晚触发，方向安全）。读数间隔取 0.7s：OCR
# 单框 10~30ms 发生在出杆之后的热路径上，逐拍读会拖垮 20Hz 控制循环。
_SCORE_CHECK_INTERVAL_S = 0.7
_EARLY_EXIT_CONFIRM_READS = 3
# 提前结算的页面锚点与回赶动作（序列中途失败时点取消/继续回到驾驶）
_SETTINGS_ANCHOR = "infinite_drive.__confirm.设置页"
_EXIT_DIALOG_ANCHOR = "infinite_drive.__confirm.退出确认框"
_SETTLE_ANCHOR = "infinite_drive.__confirm.结算页"
# 活动页（模式页）：晋级的结算落在下一关准备页，终局的结算点「结束」落回这里，
# 游戏在此自动把本轮进度归零——不需要、也不该再走放弃。
_MODE_ANCHOR = "infinite_drive.__confirm.模式页"
_EXIT_GEAR = "infinite_drive.提前退出.点齿轮"
_EXIT_LEAVE = "infinite_drive.提前退出.点退出"
_EXIT_CONFIRM = "infinite_drive.提前退出.点确认退出"
_EXIT_CANCEL = "infinite_drive.提前退出.点取消"
_EXIT_RESUME = "infinite_drive.提前退出.点继续"
# 阶段1提前结算后的流程落点：第1关已整关结算，跳过选卡2与阶段2直达结算步
# （结算页点下一关 → 下一关准备页，与阶段2自然结束后的链路共用同一批步骤）
_SETTLE_STAGE_INDEX = next(i for i, (stage, _, _) in enumerate(FLOW)
                           if stage == "结算·下一关")
# 准备页两处决策点：开始挑战（进关前）与放弃（结算后的下一关准备页）
_PREP_START_INDEX = next(i for i, (stage, _, _) in enumerate(FLOW)
                         if stage == "准备·开始")
_GIVEUP_STAGE_INDEX = next(i for i, (stage, _, _) in enumerate(FLOW)
                           if stage == "准备·放弃")
# 目标关数：暂固定 1（第1关几乎不失败；终局结算分支已就绪）。放开时升为配置项。
_TARGET_LEVEL = 1
# 失败收口路由：按当前页面把流程接回去（只负责回流程，进度由准备页关卡规则保证）
_RESUME_ROUTES: tuple[tuple[str, int, str], ...] = (
    (_SETTLE_ANCHOR, _SETTLE_STAGE_INDEX, "结算页"),
    ("infinite_drive.__confirm.准备页", _PREP_START_INDEX, "准备页"),
    (_MODE_ANCHOR, LOOP_START_INDEX, "模式页"),
    (_HALL_ANCHOR, 0, "大厅"),
)

# 结算读数稳定窗：结算页刚出现时比分会滚动、面板逐块渲染，单拍读到的可能是空串
# 或滚动中间值（2026-11-23 实测 4 轮：3 轮空、1 轮 64/「一」）。落库与「点下一关」
# 都必须等读数读完——相邻两拍两栏原文一致，且得分/关卡/总得分都能解析。
# 上限兜底页面异常：读数始终不稳定就不把流程卡死，原文照旧落库并告警。
SETTLE_READ_TIMEOUT_S = 4.0
SETTLE_READ_POLL_S = 0.25

# 选卡页出现/消失的等待上限（秒）：驾驶结束信号命中横幅时商店尚未开（源码流程：
# 计时归零→横幅动画→开店），阶段2事件介绍页（每回合必弹，选卡循环内驱赶）需
# 关闭——bounded 等待吃掉开店延迟、刷新动画与关闭耗时；超时仍不在即按失败走。
CARD_ANCHOR_WAIT_S = 15.0
# 点一槽后等商店自关的窗口（秒，硬上限）：末次选中后商店立即自关（源码
# PickRemain<=0 → _leaveShopAndClose）；非末次是候选刷新动画，锚点可能短暂
# 消失——窗口内没关 = 点击被吞或点在已选卡上 → 重选重发。
PICK_CLOSE_WINDOW_S = 6.0
# 判「商店已关」的静默门槛（秒）：锚点持续不在达此时长才算关，候选刷新的
# 短暂闪失（约 1~2s）不误判；门槛必须大于闪失时长、窗口必须容得下门槛。
PICK_CLOSE_QUIET_S = 3.0
# 选卡点击的重发预算（不含首次）：点击可能被过渡动画吞掉；重复点已选卡在游戏里
# 只弹提示不改状态（源码 CardAlreadySelected），重发无副作用。
PICK_RESEND_BUDGET = 2

# 录制帧率按阶段分档，对齐 v1 speedrush 的取证口径：
#   - 导航 / UI 段（入口、选车、选卡、结算、放弃等）3fps —— v1 导航段存图 NAV_SAVE_FPS=3Hz
#   - 驾驶段（p1/p2）10fps —— v1 驾驶段 debug 图 DebugPairWriter 的 DEBUG_FPS=10Hz
# 驾驶段要覆盖逐帧车流与 HUD 读数故取高频；UI 段停留秒级，低频即可覆盖页面切换与
# 点击落地，落盘体积同比例可控。取帧线程每拍重算，阶段切换下一拍即生效。
REC_NAV_FPS = 3.0
REC_DRIVE_FPS = 10.0
# UI 导航段的存盘策略：**导航要图、驾驶不要图**（v1 口径的延续）。
#
# 驾驶侧靠 ``probe()`` 不开调试段，控制链的取证走 DebugPairWriter（10fps），
# 不受这里影响；UI 侧（点击步、落地确认、选卡等待、提前结算子步、偶发弹窗）用
# ``run(..., save=NAV_SAVE)`` 显式声明要图——这些画面正是排查「按钮在不在、
# 有没有弹窗、页面切没切、结算页读数卡在哪一帧」的直接证据。
#
# 为什么显式传而不是改 ``DEBUG_SAVE``：它是**运行项级**声明（整局一个值），
# 改成 "on" 会让驾驶期间栈顶的 scope 也落图，既污染取证又与 writer 双写。
# 落盘频率不在这里定——core 的 NAV_SAVE_FPS（3Hz）统一管所有 nav 段。
NAV_SAVE = "on"
# 录制会话目录标签（<时间戳>_flowcheck）：程序驱动的全流程取证局
_RECORD_TAG = "flowcheck"


def _record_fps(stage: str | None) -> float:
    """当前阶段的录制帧率：驾驶段 10fps，其余（UI 导航段）3fps。

    口径对齐 v1：驾驶段对应 DebugPairWriter 的 10Hz debug 图，导航段对应 core
    nav 图的 3Hz 存图。``stage`` 取 ``_stage_name``（主线程在 _run_flow 里写，
    GIL 下读 str 引用是原子的），线程每拍调用，阶段切换下一拍即生效。
    """
    return REC_DRIVE_FPS if stage in _DRIVE_STAGES else REC_NAV_FPS


def _record_root() -> Path:
    """录制语料根：``debug/infinite_drive/``（用户数据目录，与调试产物同家）。"""
    return debug_dir() / "infinite_drive"


def _camera_button():
    from maaracing_master.core.vgamepad_lazy import vg

    return vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_SHOULDER


def _round_total_field() -> dict:
    """连刷轮数字段声明；预计用时真源 = 历史程序局的轮均结算间隔。

    unit_seconds 是宿主通用语义（每 1 单位配置值的预计秒数），前端按当前值
    即时乘出「预计用时」；没有历史（返回 None）就不带该成员，不冒充有依据。
    """
    field: dict = {"key": "round_total", "type": "stepper", "label": "循环轮数",
                   "min": 0, "max": _ROUND_TOTAL_MAX, "step": 1, "suffix": "轮",
                   "description": "本次运行连跑的循环数：从关卡挑战到结算算一轮，"
                                  "胜负都计入；0 = 不限。预计用时按历史对局估出。"}
    per_round = dashboard_store.median_round_seconds()
    if per_round is not None:
        field["unit_seconds"] = round(per_round)
    return field


def _build_config_ui(source_mode: bool) -> dict:
    """配置表单声明；录制字段只在源码模式出现。

    录制是取证旁路，正式包不该给用户这个开关；整字段不下发，比渲染后再隐藏
    更彻底。显隐由驾驶模式决定：直线行驶档不显示录制，避免给无需人工语料的
    场景添开关。录制字段的 visible_if 只在字段本身下发时才声明——否则契约
    规范化会因引用未声明字段而丢弃条件并告警。测试通过入参覆盖两种模式。
    """
    groups = [{"title": "驾驶", "fields": [
        _round_total_field(),
        {"key": "drive_mode", "type": "segmented", "label": "驾驶模式",
         "options": [{"value": mode, "label": label}
                     for mode, label in _DRIVE_MODES.items()]},
    ]}]
    if source_mode:
        groups.append({"title": "录制", "fields": [
            {"key": "record_mode", "type": "switch", "label": "录制人工语料",
             "description": "程序不会操作车辆，只记录你用物理手柄驾驶的画面"
                            "与操作，作为自动驾驶仪的影子数据落盘到调试目录。",
             "visible_if": {"key": "drive_mode", "op": "not_equals",
                            "value": "straight"}},
        ]})
    return {"groups": groups}


def _refresh_config_ui() -> None:
    """结算落库后重建表单声明：轮均用时随记录增长，CONFIG_UI 是类属性，
    重新赋值才对下一次配置读取可见。记录只由本模块落库写入，落库点重建即
    覆盖全部真实变化；面板在运行结束重建任务列表时重取配置，届时可见。"""
    InfiniteDriveModule.CONFIG_UI = _build_config_ui(SOURCE_MODE)


def _normalize_drive_mode(value) -> str:
    """档位归一：只接受已知档位，其余回落直行（配置读回与运行时共用一条判据）。"""
    return value if isinstance(value, str) and value in _DRIVE_MODES else "straight"


def _normalize_round_total(value) -> int:
    """轮数归一：非数值回落默认，负数归零，上限钳到协议允许的最大值。"""
    try:
        total = int(value) if isinstance(value, (int, float, str)) else _ROUND_TOTAL_DEFAULT
    except (TypeError, ValueError):
        total = _ROUND_TOTAL_DEFAULT
    return min(_ROUND_TOTAL_MAX, max(0, total))


def _probe_budget(deadline: float) -> float:
    """单次探针预算不超过业务等待的剩余量。"""
    return max(0.05, min(PROBE_BUDGET_S, deadline - time.monotonic()))


def _best_card_slot(names: Sequence[str]) -> int:
    """按卡面名优先级选槽；纯函数，选卡与离线仿真共用。"""
    best_rank = flow_data.CARD_PRIORITY_DEFAULT
    best_slot = flow_data.CARD_PICK_SLOT
    for i, name in enumerate(names):
        rank = flow_data.CARD_PRIORITY.get(normalize_text(name), flow_data.CARD_PRIORITY_DEFAULT)
        if rank < best_rank:
            best_rank, best_slot = rank, i
    return best_slot


def _settlement_readable(score_text: str, progress_text: str) -> bool:
    """这一拍结算读数是否「读完」：得分可解析，且进度含关卡号与关卡总数与总得分。

    三项齐全是页面渲染完成的判据——滚动中的比分能解析成数字（实测读到过 64），
    所以单看得分不够；总得分缺失说明进度条还没画完。
    """
    parsed = dashboard_store.parse_progress(progress_text)
    return (dashboard_store.parse_score(score_text) is not None
            and parsed is not None and parsed[2] is not None)


class InfiniteDriveModule(ActivityModule):
    """极速狂飙 v2 活动模块。"""

    ID = _PLUGIN_ID
    # 对外模块名沿用玩法名；infinite_drive/无限驾驶只是内部代号（插件 ID 与文档用语）
    NAME = "极速狂飙"
    STAGE_ORDER: list[str] = [stage for stage, _, _ in FLOW]
    REQUIRES_GAMEPAD_EXCLUSIVE = True
    REQUIRES: frozenset[str] = frozenset({"capture", "gamepad"})
    REQUIRED_ASSETS: tuple[str, ...] = ()
    COVER = "cover.jpg"
    DEBUG_SAVE = "self"
    DASHBOARD_CONTRACT = 1

    # ---------- 配置面（契约见 core/config_ui_contract.py） ----------

    DEFAULT_MODULE_CONFIG: dict = {"drive_mode": "straight", "record_mode": False,
                                   "round_total": _ROUND_TOTAL_DEFAULT}
    CONFIG_UI_CONTRACT = 2
    CONFIG_UI = _build_config_ui(SOURCE_MODE)

    @classmethod
    def normalize_config(cls, config: dict) -> dict:
        """施加档位不变量与轮数边界：非法档位回落默认，直行档不保留录制开启态。

        core 在读回存档与接收 GUI 写入前各调一次；类判据与实例写入同样共用
        它，让「界面藏起开关」与「功能确实关闭」出于同一条判据，不靠各处补检查。

        入参可能是**只含本次提交键的稀疏补丁**：缺失键不补默认值，否则会覆盖
        用户刚设的轮数；需要看完整组合的约束交给 ``normalize_effective_config``。
        """
        out = dict(config)
        if "drive_mode" in out:
            out["drive_mode"] = _normalize_drive_mode(out["drive_mode"])
        if out.get("drive_mode") == "straight" and "record_mode" in out:
            out["record_mode"] = False
        if "round_total" in out:
            out["round_total"] = _normalize_round_total(out["round_total"])
        return out

    @classmethod
    def normalize_effective_config(cls, config: dict) -> dict:
        """完整键集上的有效配置：先定最终档位，再按它施加录制与轮数约束。

        单键更新组合约束的入口：例如当前直行档时单键提交「录制开」，合并态
        归一必须把录制关掉，避免之后只切档位时把开启态重新带出来。
        """
        out = dict(cls.DEFAULT_MODULE_CONFIG)
        out.update(config)
        out["drive_mode"] = _normalize_drive_mode(out.get("drive_mode"))
        out["record_mode"] = (bool(out.get("record_mode"))
                              and out["drive_mode"] != "straight")
        out["round_total"] = _normalize_round_total(out.get("round_total"))
        return out

    # 线程名 → 中文别名（core 嗅探线程后按此贴标签）
    THREAD_LABELS: dict[str, str] = {
        "infinite_drive-rec-capture": "录制取帧",
        "infinite_drive-rec-frames": "录制写帧",
        "infinite_drive-rec-pad": "录制手柄",
    }

    # ---------- 启动约束（按本次配置求值，见基类说明） ----------

    @classmethod
    def required_capabilities(cls, config: dict | None = None) -> frozenset[str]:
        """录制模式不需要虚拟手柄能力：驾驶期间由玩家接管。

        不这么分的话，机器上没装虚拟手柄驱动时连"只录不控"都启动不了；录制期
        用户以物理手柄驾驶，虚拟手柄本就不该在场。
        """
        cfg = cls.normalize_effective_config(config or {})
        caps = set(cls.REQUIRES)
        if bool(cfg["record_mode"]):
            caps.discard("gamepad")
        return frozenset(caps)

    @classmethod
    def requires_exclusive_gamepad(cls, config: dict | None = None) -> bool:
        """录制模式不独占手柄：验证轮的驾驶阶段可由用户以物理手柄驾驶。"""
        cfg = cls.normalize_effective_config(config or {})
        if bool(cfg["record_mode"]):
            return False
        return cls.REQUIRES_GAMEPAD_EXCLUSIVE

    @classmethod
    def config_summary(cls, config: dict) -> list[str]:
        """任务卡摘要：档位/录制之外带连刷轮数，标题栏直读本次设置。"""
        cfg = cls.normalize_effective_config(config)
        total = cfg["round_total"]
        chip = "连刷不限" if total <= 0 else f"连刷 {total} 轮"
        if bool(cfg["record_mode"]):
            return ["录制: 开", chip]
        mode = _DRIVE_MODES.get(cfg["drive_mode"])
        return [f"驾驶: {mode}", chip] if mode else [chip]

    def __init__(self, ctx: ActivityContext):
        super().__init__(ctx)
        self._graph: NavGraph | None = None
        self._running = False
        self._stage_name: str | None = None
        self._task_grp = None   # 任务级 L1 句柄（整模块一张卡）
        self._log_grp = None    # 当前轮次 L2 句柄；轮次开合不收任务级组
        # 任务级终态聚合：启动阶段失败或任一轮 failure 抬成任务失败；任一轮 warning 留降级标记
        self._task_failed = False
        self._task_warned = False
        self._ocr: RapidOcrEngine | None = None
        self.last_settlement: dict[str, object] = {}
        self._drive_mode = self.DEFAULT_MODULE_CONFIG["drive_mode"]
        # 连刷轮数（0 = 不限）：本次运行一共跑几轮循环，胜负都算
        self._round_total = int(self.DEFAULT_MODULE_CONFIG["round_total"])
        self._lane_drive: LaneDrive | None = None
        # 录制模式：开启后全程落盘取证（真源配置键 record_mode，默认关）
        self._record_mode = bool(self.DEFAULT_MODULE_CONFIG["record_mode"])
        self._recorder: DriveRecorder | None = None
        self._record_stop: threading.Event | None = None
        self._record_thread: threading.Thread | None = None
        # 偶发弹窗 OCR 兜底的限频时刻（单调钟；0 = 立即可扫）
        self._next_sweep_at = 0.0
        # 流程外页面探测（限频时刻）/ 本轮被打断标记 / 连续恢复计数 / 当前步序号
        # （序号供探测门用：入口链第 0 步本来就在大厅，探了没有新信息）
        self._next_hall_at = 0.0
        self._hall_reset = False
        # 最近一次大厅探测结论：限频窗口内复用同一份证据，不能把「没查」当「不在」
        self._last_hall: bool | None = None
        self._resume_attempts = 0
        self._stage_index = 0
        # 当前关卡号：准备页横幅读出（决定目标分与多关推进），0 = 尚未读到
        self._current_level = 0
        # 提前结算触发框（区域真源 pve_score，右缘收在头像之前防 OCR 并读虚增）；
        # 缺键是插件资产残缺，启动即报错不静默降级
        regions = load_hud_regions()
        if "pve_score" not in regions:
            raise KeyError("hud_regions.json 缺 pve_score（提前结算触发框）")
        self._score_roi: list[float] = regions["pve_score"]
        # 触发读数引擎初始化/识别失败后停用提前结算（只告警一次，驾驶循环不再碰 OCR）
        self._score_trigger_disabled = False
        # 阶段1提前结算落点标记：_run_flow 据此跳过选卡2与阶段2直达结算步
        self._p1_settled_early = False
        # 本次运行的结算计数（看板记录的局内序号）
        self._settlement_round = 0
        # 当前轮次与局前缀（控制局调试图的段目录名真源；_run_flow 每轮刷新）
        self._round_no = 0
        self._round_stamp: str | None = None
        # 本轮结算到位但胜负面未能解析：轮尾据此把终态降为 warning。
        self._round_win_unknown = False

    @property
    def current_stage(self) -> str | None:
        return self._stage_name

    # ---------- 结构化日志组归属（任务级 L1 卡 + 轮次级 L2 阶段块） ----------
    # 组是 GUI 卡片的真源：模块启动开一张任务级 L1 卡，每轮开一个嵌在卡内的
    # L2 阶段块，轮尾一次性按显式终态收轮次组；任务级组由 start 的 finally 收口。
    # 选卡与驾驶不再单独开组，只写本轮阶段进度；首轮前的启动故障保持无组，
    # 落入「其他日志」。轮次句柄与任务级句柄分开持有，轮次开合不得收掉任务级组。

    def _tlog(self, msg: str, level: str = "INFO", *, layer: str = "detail") -> None:
        """阶段日志：轮次组开期间归当前 L2 组，无组时落普通日志（测试桩/前提判定）。

        `layer=report` 标记轮次成果（结算、轮尾终态句、刷满提示），`detail`
        标记过程和诊断（点击、跳转、等待、页面确认等无成果动作）。
        """
        fields: dict[str, str] = {"layer": layer}
        g = self._log_grp
        if g is not None:
            g.log(msg, level, fields=fields)
        else:
            logger.log(msg, level)

    def _open_task_grp(self) -> None:
        """开任务级 L1 组；句柄独立持有，轮次开合与收组都不碰它。"""
        if getattr(logger, "group", None) is None:
            logger.log("[极速狂飙] 任务")   # 测试桩无 group()：保留 legacy 单行行为
            return
        self._task_grp = logger.group(
            "[极速狂飙] 任务", kind="session",
            fields={"module_name": self.NAME})

    def _open_grp(self, title: str, kind: str, *, round_no: int | None = None) -> None:
        """开轮次 L2 组；上一轮次组先按组内告警/错误自动收尾，并把组号同步给导航图。"""
        if getattr(logger, "group", None) is None:
            logger.log(title)   # 测试桩无 group()：保留 legacy 单行行为
            return
        self._end_grp()
        fields: dict[str, str | int] = {"module_name": self.NAME}
        if round_no is not None:
            fields["round_no"] = round_no
            parent = getattr(self._task_grp, "id", None)
            if parent is not None:
                fields["parent_group_id"] = parent
        self._log_grp = logger.group(title, kind=kind, fields=fields)
        self._sync_log_group()

    def _end_grp(self, outcome: str | None = None) -> None:
        """收尾当前轮次组；outcome 缺省按组内 ERROR/WARNING 自动推导终态。幂等。"""
        g = self._log_grp
        if g is None:
            return
        self._log_grp = None
        g.end(outcome)
        self._sync_log_group()

    def _end_task_grp(self, outcome: str) -> None:
        """收尾任务级组；恰收一次、幂等——重复调用空转，不产生迟到 group_end。"""
        g = self._task_grp
        if g is None:
            return
        self._task_grp = None
        g.end(outcome)

    def _note_round_outcome(self, outcome: str | None) -> None:
        """把一轮的终态并入任务级聚合：failure 抬成任务失败，warning 留降级标记。"""
        if outcome == "failure":
            self._task_failed = True
        elif outcome == "warning":
            self._task_warned = True

    def _task_outcome(self, stopped: bool) -> str:
        """任务级终态：失败 > 主动停止 incomplete > 轮次 warning > 正常 success。"""
        if self._task_failed:
            return "failure"
        if stopped:
            return "incomplete"
        if self._task_warned:
            return "warning"
        return "success"

    def _sync_log_group(self) -> None:
        """把当前轮次组号交给导航图：图动作的日志在派发点取快照，不读隐式当前组。"""
        graph = self._graph
        sync = getattr(graph, "set_log_group", None)
        if sync is not None:
            sync(getattr(self._log_grp, "id", None))

    # ---------- 模块配置（GUI 读写；运行实况走 _state） ----------

    def get_module_config(self) -> dict:
        """读配置。运行中由 sidecar 路由到本实例，``_state`` 是录制实况。"""
        rec = self._recorder
        stats = rec.stats if rec is not None else None
        effective = self.normalize_effective_config({
            "drive_mode": self._drive_mode, "record_mode": self._record_mode,
            "round_total": self._round_total})
        return {
            "drive_mode": effective["drive_mode"],
            "record_mode": bool(effective["record_mode"]),
            "round_total": int(effective["round_total"]),
            "_state": {
                "recording": bool(rec is not None and rec.running),
                "frames": int(stats["frames_written"]) if stats else 0,
                "frames_dropped": int(stats["frames_dropped"]) if stats else 0,
                "pad_samples": int(stats["pad_samples"]) if stats else 0,
                "record_dir": str(_record_root()),
            },
        }

    def set_module_config(self, config: dict) -> dict:
        """写配置。控制器在启动时注入实例；非法值与非法组合归一为可执行状态。"""
        if isinstance(config, dict):
            merged = {
                "drive_mode": self._drive_mode,
                "record_mode": self._record_mode,
                "round_total": self._round_total,
            }
            merged.update({k: v for k, v in config.items()
                           if k in self.DEFAULT_MODULE_CONFIG})
            effective = self.normalize_effective_config(merged)
            self._drive_mode = effective["drive_mode"]
            self._record_mode = effective["record_mode"]
            self._round_total = effective["round_total"]
        return self.get_module_config()

    def config_status(self) -> dict | None:
        """录制进度状态行；未开录制或未在跑返回 None（正常态不占行）。"""
        rec = self._recorder
        if rec is None or not rec.running:
            return None
        st = rec.stats
        dropped = int(st["frames_dropped"])
        text = f"录制中：已写 {st['frames_written']} 帧"
        if dropped:
            text += f" · 丢帧 {dropped}"
        return {"text": text, "level": "ok" if not dropped else "warn"}

    def manual_input_active(self) -> bool:
        """录制轮的驾驶阶段由用户自行驾驶：急停按键检测暂停（急停只对程序操作期生效）。"""
        return bool(self._record_mode and self._recorder is not None
                    and self._stage_name in _DRIVE_STAGES)

    def start(self, start_from: str | None = None) -> bool:
        assert self.ctx is not None, "离线模式（ctx=None）不可调用 start()"
        if not self.ctx.connect():
            logger.log("[极速狂飙] 窗口连接失败，模块终止", "ERROR")
            return False
        if not self.ctx.check_window_aspect():
            logger.log("[极速狂飙] 游戏窗口不是 16:9（模板与 ROI 按 720p 设计），模块终止", "ERROR")
            return False
        self._running = True
        # 启动决策同样过档位判据：绕过 set_module_config 写进来的录制态不生效。
        self._record_mode = bool(self.normalize_config({
            "drive_mode": self._drive_mode,
            "record_mode": self._record_mode})["record_mode"])
        record_active = self._record_mode
        ok = False
        try:
            self._open_task_grp()
            # 首轮前的启动故障保持无组 ERROR，落入「其他日志」：即使任务级组
            # 已开着，这两行也不走会归组的 _tlog；正常初始化信息写进首轮正文。
            graph = NavGraph(self.ctx)
            graph.add_plugin(PIPELINE_DIR, IMAGE_DIR)
            # 崩溃层退路（core.hall_return）按名取退出控件规格（startup.spec.*），
            # 规格住在启动链 bundle 里；位置定义只有 builtin_steps 一份，不装它这一层
            # 会静默跳过所有控件、空转到上限。
            graph.add_plugin(STARTUP_PIPELINE, STARTUP_IMAGE_DIR)
            self._graph = graph
            if not graph.load():
                self._task_failed = True
                logger.log("[极速狂飙] 资源加载失败，模块终止", "ERROR")
                self._graph = None
                return False
            # 模块自包含：上游可能停在经理大厅，先归一到赛车大厅再进玩法入口。
            # 启动前已被停止时不再起跑归一，交给 _run_flow 按停止收口。
            if self.ctx.lifecycle.running and not graph.run(
                    STARTUP_HALL_NORMALIZE, reached="startup.done",
                    deadline_s=STARTUP_HALL_NORMALIZE_S):
                self._task_failed = True
                self._tlog("未归一到赛车大厅，模块终止", "ERROR", layer="report")
                self._graph = None
                return False
            index = 0
            if start_from:
                names = [s for s, _, _ in FLOW]
                if start_from in names:
                    index = names.index(start_from)
            if record_active:
                self._begin_recording()
            elif self._drive_mode == "depth":
                try:
                    self._lane_drive = LaneDrive()
                    self._lane_drive.start()
                except Exception as exc:  # noqa: BLE001 —— 模型缺失或会话启动失败
                    self._task_failed = True
                    logger.log(f"[极速狂飙] 自动驾驶启动失败，请检查模型包：{exc}", "ERROR")
                    return False
            ok = self._run_flow(index)
        except BaseException:
            # 未预期异常逃出流程：任务级卡按失败收口，异常原样上抛（不吞）。
            self._task_failed = True
            raise
        finally:
            stopped = False
            try:
                if self._lane_drive is not None:
                    self._lane_drive.stop()
                    self._lane_drive = None
                # 控制器先置停止事件，再通知模块 stop()，两处信号都参与判定。
                stopped = not (self._running and self.ctx.lifecycle.running)
                self._stop_recording("stopped" if stopped else "normal")
            except BaseException:
                self._task_failed = True
                raise
            finally:
                # 资源收尾失败时也要关组。轮次通常已结束，这里只兜底。
                self._end_grp("incomplete" if stopped else None)
                self._end_task_grp(self._task_outcome(stopped))
                self._stage_name = None
        return ok

    def stop(self) -> None:
        self._running = False
        if self._graph is not None:
            self._graph.request_stop()

    def cleanup(self) -> bool:
        self._running = False
        # start 的 finally 通常已收；防御性幂等调用，异常路径漏收时兜底
        self._stop_recording("cleanup")
        if self._graph is not None:
            ok = self._graph.shutdown()
            self._graph = None
            return ok
        return True

    # ---------- 全程录制（录制模式；旁路，失败不阻断流程） ----------

    def _begin_recording(self) -> None:
        """起全程录制器与取帧线程；失败只告警不中止（录制失败不该拦验证跑）。

        录的是**整个流程会话**（UI 步进 + 驾驶阶段），不是 v1 式按驾驶阶段分会话：
        v2 验证目标是全链路落地（页面衔接、点击落地、选卡与结算读数），驾驶段只是
        其中两段。source 记 control（程序驱动会话）；驾驶阶段用户以物理手柄驾驶时
        手柄样本照录，meta.pad_samples 可查。叠加图不产——本骨架无控制链决策可叠。
        """
        assert self.ctx is not None
        try:
            root = _record_root()
            stamp = logger.session_token or time.strftime("%Y%m%d_%H%M%S")
            session = make_session_dir(root, tag=_RECORD_TAG, stamp=stamp)
            picked = fresh_session_dir(root, session.name)
            if picked != session:
                logger.log(f"[极速狂飙] 会话目录 {session.name} 已存在，改写到 {picked.name}",
                           "WARNING")
            rec = DriveRecorder(picked, source=SOURCE_CONTROL)
            rec.start()
            stop = threading.Event()
            self._record_stop = stop
            self._record_thread = threading.Thread(
                target=self._record_sampler, args=(rec, stop),
                name="infinite_drive-rec-capture", daemon=True)
            self._record_thread.start()
            self._recorder = rec
            logger.log(f"[极速狂飙] 全程录制开启 → {picked}", "INFO")
        except Exception as exc:  # noqa: BLE001 —— 录制失败不阻断流程
            self._recorder = None
            self._record_thread = None
            self._record_stop = None
            logger.log(f"[极速狂飙] 录制器启动失败（本轮不录制）: {exc!r}", "WARNING")

    def _record_sampler(self, rec: DriveRecorder, stop: threading.Event) -> None:
        """全程取帧线程：与流程线程同源 ``frame_with_age``（只读 WGC 中心缓存），
        按当前阶段帧率（导航 3fps / 驾驶 10fps）喂录制器；帧缺席跳过——录制是旁路，
        不得反压流程。每拍重算间隔，驾驶段起止的帧率切换无需重启线程。"""
        assert self.ctx is not None
        while not stop.is_set():
            t0 = time.perf_counter()
            interval = 1.0 / _record_fps(self._stage_name)
            frame, fid, ts_ns, age_ms = self.ctx.capture.frame_with_age()
            if frame is not None:
                rec.record_frame(frame, frame_id=fid, ts_ns=ts_ns, age_ms=age_ms)
            stop.wait(max(0.0, interval - (time.perf_counter() - t0)))

    def _stop_recording(self, reason: str = "normal") -> None:
        """收录制：先停取帧线程（不再喂帧），再停录制器 flush 落 meta。幂等。"""
        stop = self._record_stop
        if stop is not None:
            stop.set()
        thread = self._record_thread
        if thread is not None:
            thread.join(timeout=5.0)
        self._record_thread = None
        self._record_stop = None
        rec = self._recorder
        self._recorder = None
        if rec is not None:
            rec.stop(reason)

    # ---------- 控制局 raw 调试图（debug 开关闸；v1 口径的延续） ----------

    def _debug_enabled(self) -> bool:
        """debug/ 产物面总闸（ctx.debug.enabled；ctx 无该面=关）。

        管控制局的 raw 调试图（``debug/<会话>/infinite_drive/drive/<局前缀>_p<阶段>/``，
        10fps 节流）。**录制语料不受此门**——录制模式（record_mode）的全程取证
        是独立旁路；与 v1 同一收口：人工局由录制器写同一套布局，控制局才建
        writer，两种局不会同时写一个目录。"""
        return bool(getattr(getattr(self.ctx, "debug", None), "enabled", False))

    def _begin_debug_view(self, phase: str) -> DebugPairWriter | None:
        """起控制局调试图落盘器并登记行为清单段；失败只告警返回 None。

        产物两面：`raw/` 是证据帧（干净像素，标定与训练只认它），
        `<seq>_hud.jpg` 是叠加视图；索引 `file` 恒指 raw，`hud` 指视图
        （渲染失败写 null）。行为清单因此声明
        ``annotations="external" views=["hud"]``——标注不在索引里，通用读侧
        不得按「行里没有 overlay」判它是旧版落盘。
        布局与索引字段与录制局同一套（session_layout 唯一口径）。局前缀按**局**
        生成（_run_flow 每轮刷新），同一局的两个驾驶阶段共用——不能用会话编号
        代替：同一次启动连跑多局会互相覆盖。"""
        if not self._debug_enabled():
            return None
        try:
            stamp = self._round_stamp or time.strftime("%Y%m%d_%H%M%S")
            session = logger.session_token or time.strftime("%Y%m%d_%H%M%S")
            phase_no = int(phase[1:])
            behavior = drive_behavior_dir(debug_dir() / session)
            upsert_drive_segment(behavior, round_no=self._round_no,
                                 phase=phase_no, stamp=stamp)
            return DebugPairWriter(behavior / f"{stamp}_p{phase_no}",
                                   phase=phase_no, round_no=self._round_no)
        except Exception as exc:  # noqa: BLE001 —— 取证是旁路，不阻断驾驶
            self._tlog(f"调试图落盘器启动失败（本轮不存图）: {exc!r}",
                       "WARNING", layer="detail")
            return None

    def _finish_debug_segment(self, run_dir: Path) -> None:
        """阶段收尾：重建行为级帧索引；无清单静默跳过，失败只告警。"""
        try:
            behavior = drive_behavior_dir(run_dir.parents[2])
            if (behavior / "manifest.json").is_file():
                rebuild_drive_index(behavior)
        except Exception as exc:  # noqa: BLE001 —— 收尾失败不阻断流程
            self._tlog(f"驾驶取证索引重建失败: {exc!r}", "WARNING",
                       layer="detail")

    # ---------- 流程推进 ----------

    def _run_flow(self, index: int) -> bool:
        assert self._graph is not None
        round_no = 0
        # 连刷上限（胜负都算一轮；0 = 不限）：刷满即正常收尾，停止信号优先于轮数。
        while self._running and (self._round_total <= 0
                                 or round_no < self._round_total):
            # 新轮开组前按现有停止判据再查一次：停止已到达就不新开一张轮卡。
            if self._stop_received():
                return True
            round_no += 1
            # 局前缀每轮刷新：控制局调试图的两个驾驶阶段共用（段目录名真源）
            self._round_no = round_no
            self._round_stamp = time.strftime("%Y%m%d_%H%M%S")
            # 组边界即轮次边界：一轮一张卡，选卡与驾驶只写本轮阶段进度。
            self._open_grp(f"[极速狂飙] 第 {round_no} 轮", "session", round_no=round_no)
            if round_no == 1:
                rounds_text = ("不限轮数" if self._round_total <= 0
                               else f"连刷 {self._round_total} 轮")
                mode_text = (_DRIVE_MODES[self._drive_mode]
                             + ("，录制开启" if self._record_mode else ""))
                self._tlog(f"{rounds_text}，{mode_text}")
            # 异常路径的保守终态；正常轮尾改写为 success / warning。
            outcome = "failure"
            settled = False
            fail_reason: str | None = None
            self._round_win_unknown = False
            try:
                while index < len(FLOW):
                    if not self._running:
                        outcome = "incomplete"
                        return True
                    stage, node, phase = FLOW[index]
                    self._stage_name = stage
                    self._stage_index = index
                    if (stage == "入口·娱乐玩法"
                            and self._graph.run(STEP_CONFIRM["入口·极速狂飙"],
                                                STEP_CONFIRM["入口·极速狂飙"],
                                                save=NAV_SAVE)):
                        # 游戏记住上次位置，可能直接落在本活动的模式页：点左列
                        # 娱乐玩法 tab 会把页面拉回去。模式页在位时跳过该入口步，
                        # 下一步的落地确认自然免点，直接走关卡挑战。
                        index += 1
                        continue
                    if stage in OPTIONAL_STAGES:
                        if not self._graph.run(_CAR_SELECT_ANCHOR, _CAR_SELECT_ANCHOR,
                                               save=NAV_SAVE):
                            index += 1
                            continue
                    if stage == "准备·开始":
                        # 进关前读关卡号：超过目标（含中断后被服务端推进）就转放弃，
                        # 由放弃把进度归零回第1关，下一次进关自然对齐。
                        level = self._read_level()
                        if level is not None and level <= _TARGET_LEVEL:
                            self._current_level = level
                            self._tlog(f"第 {level} 关，目标分 {self._target_score()}")
                        else:
                            self._tlog(f"准备页第 {level} 关（目标 {_TARGET_LEVEL} 关），放弃归零")
                            index = _GIVEUP_STAGE_INDEX
                            continue
                    elif stage == "准备·放弃":
                        # 结算后的下一关准备页：关卡正好前进一级且仍在目标内才继续打，
                        # 其余（不前进 / 读不出 / 超目标）一律放弃归零。
                        level = self._read_level()
                        if (level is not None and level == self._current_level + 1
                                and level <= _TARGET_LEVEL):
                            index = _PREP_START_INDEX
                            continue
                    if stage == "结算·下一关":
                        self._read_settlement()
                    if node is None:
                        assert phase is not None
                        if phase in ("card1", "card2"):
                            ok = self._pick_cards(phase)
                        else:
                            ok = self._drive(phase)
                        if not ok:
                            resumed = self._resume_from(stage)
                            if resumed is None:
                                if self._alive():
                                    fail_reason = f"「{stage}」未正常结束，本轮中止"
                                    outcome = "failure"
                                    return False
                                outcome = "incomplete"
                                return True
                            index = resumed
                            continue
                        if phase == "p1" and self._p1_settled_early:
                            # 第1关已提前整关结算：跳过选卡2与阶段2直达结算步——
                            # 结算页已在位，与阶段2自然结束共用同一批后续步骤。
                            self._p1_settled_early = False
                            index = _SETTLE_STAGE_INDEX
                            continue
                    else:
                        if not self._run_step(node, stage):
                            resumed = self._resume_from(stage)
                            if resumed is None:
                                if self._alive():
                                    fail_reason = f"步骤「{stage}」未落地，本轮中止"
                                    outcome = "failure"
                                    return False
                                outcome = "incomplete"
                                return True
                            index = resumed
                            continue
                        if stage == "结算·下一关":
                            ended = self._settle_ends_run()
                            if ended is None:
                                # 落点未知：既不按终局收，也不按晋级继续开下一轮。
                                if self._alive():
                                    fail_reason = "终局落点未确认，本轮中止"
                                    outcome = "failure"
                                    return False
                                outcome = "incomplete"
                                return True
                            if ended:
                                # 终局结算（挑战失败 / 本轮关卡跑满）：结算按钮是「结束」，已回
                                # 活动页且游戏自动归零进度——本轮到此为止，回关卡挑战开
                                # 下一轮（break 走轮尾的常规收尾，轮数照常计入）。
                                settled = True
                                break
                    self._hall_reset = False
                    self._last_hall = None
                    index += 1
                # 一轮正常走完：连续恢复计数清零（收口按连续次数设上限）
                self._resume_attempts = 0
                index = LOOP_START_INDEX
                # 结算到位但胜负面未解析：流程可继续，轮卡按 warning 收。
                outcome = "warning" if self._round_win_unknown else "success"
                if self._running and round_no == self._round_total:
                    self._tlog(f"已完成设定的 {self._round_total} 轮", layer="report")
            finally:
                # 每个已起的轮卡都在这里收口一次；start 的 finally 只兜底。
                if not settled:
                    if outcome == "incomplete":
                        self._tlog("已停止，本轮未完成", "INFO", layer="report")
                    elif outcome == "warning":
                        self._tlog("本轮结束，有未确认项", "WARNING", layer="report")
                    elif outcome == "success":
                        self._tlog("本轮结束", "INFO", layer="report")
                    else:
                        self._tlog(fail_reason or "本轮异常中止", "ERROR", layer="report")
                self._end_grp(outcome)
                self._note_round_outcome(outcome)
        return True

    def _alive(self) -> bool:
        """运行中且宿主生命周期还在跑。

        ctx 只会在未完成装配的测试夹具里为 None：真实运行必已绑定，这里按
        「已停止」处理，不让它变成一个抛到流程外的 AttributeError。
        """
        return bool(self._running and self.ctx is not None
                    and self.ctx.lifecycle.running)

    def _stop_received(self) -> bool:
        """本次收束是否源于停止（模块已停，或控制器停止事件已置位）。

        controller.stop 先置停止事件再调模块 stop()，事件先于通知到达——只看
        _running 会把「事件已置位、通知未到」的窗口误判成失败。
        """
        return not self._alive()

    def _run_step(self, action_node: str, stage: str) -> bool:
        """发一次 UI 点击并有限重发；成功 = 落地锚点在位（点击只是让它出现的首选手
        段，不是成功条件）。

        落地页在点之前就在位时直接算落地、不发点击：中断后服务端把流程推进到
        下一屏（本步的落地页）时，「点完之后页面才变化」永远不成立，旧判据会把
        已经到位的页面判成失败。

        **落地确认不过窗就重发点击**——settle 的「源按钮已消失」只是提前成功的
        旁证，不是免重发的豁免凭据：它盯着的是模板分数，页面焦点抖动/转场动画
        的中间帧能让分数瞬间掉到阈值下（2026-11-21 真机实测：娱乐玩法页签静止态
        0.985 分，点击后 125ms 的抖动帧却读到 0.766 < 0.8 被判「已生效」，而游戏
        实际没切页，旧逻辑随后只等落地页不重发，11 秒后预算耗尽中止）。若点击
        真已生效，重发这边的识别会因源按钮已消失而快速落空（不吃输入、不发点击），
        代价只是一次识别超时；若被吞（本例），重发就是唯一的自救路径。
        """
        assert self._graph is not None
        assert self.ctx is not None
        if self._hall_reset:
            return False
        confirm_node = STEP_CONFIRM.get(stage)
        if confirm_node is None:
            return self._graph.run(action_node, action_node, save=NAV_SAVE)
        machine = StepMachine(max_retries=STEP_MAX_RETRIES, window_s=STEP_WINDOW_S,
                              clock=time.monotonic)
        send_click = True
        last_click_sent = False
        landed_ever = False
        clicked_once = False
        confirm_pre = self._graph.run(confirm_node, confirm_node, save=NAV_SAVE)
        if confirm_pre:
            # 落地页已在位（游戏自己走到了、或上一次点击迟到落地）：本步免点。
            # 点击只是手段，成功条件统一为「落地页在位」——中断后服务端把流程
            # 推进到下一屏时，旧判据「必须点完之后页面才变化」永远不成立。
            self._tlog(f"[无限驾驶] 「{stage}」落地页已在位，免点", "DEBUG")
            return True
        while self._running and self.ctx.lifecycle.running:
            if send_click:
                machine.arm()
                self._graph.last_click_landed = None
                self._graph.last_click_sent = False
                self._graph.run(action_node, action_node, save=NAV_SAVE)
                send_click = False
                landed = getattr(self._graph, "last_click_landed", None)
                click_sent = bool(getattr(self._graph, "last_click_sent", False))
                if landed is True:
                    landed_ever = True
                elif landed is None and clicked_once and not click_sent:
                    landed_ever = True
                if click_sent:
                    clicked_once = True
                last_click_sent = click_sent
            page_ok = self._graph.run(confirm_node, confirm_node, save=NAV_SAVE)
            was_pre = confirm_pre
            page_changed = page_ok and not was_pre and clicked_once
            confirm_pre = page_ok
            cmd = machine.observe(
                Verdict.SUCCESS if (page_ok and (was_pre or landed_ever or page_changed))
                else Verdict.PENDING)
            if cmd is Command.DONE:
                return True
            if cmd is Command.RETRY:
                # 落地确认没过窗就重发点击，settle 判「已生效」不豁免（见方法
                # docstring）；重发前做一次偶发弹窗兜底（限频）——奖励链/通行证
                # 升级这类弹窗盖住按钮时，重发的识别永远落空，先赶再发。
                hall = self._poll_hall()
                if hall is True:
                    return False
                if hall is None:
                    # 大厅查询本次没取得结果：未知不构成「还在流程内」的证据，
                    # 本轮不派发原动作，等下一次观测或预算耗尽。
                    send_click = False
                    continue
                slide = _STEP_SLIDE_BEFORE_RETRY.get(stage)
                if slide and not last_click_sent:
                    # 上一次连点击都没发出（目标 tab 不在视野）：先滑一次；
                    # 滑完由本步自己重发点击并记账，滑左列不再自带点击，
                    # 避免「影子点击」绕过 clicked_once/landed_ever。
                    self._graph.run(slide, slide, save=NAV_SAVE)
                    if self._hall_reset:
                        return False
                self._sweep_transient_popup()
                if self._hall_reset:
                    return False
                send_click = True
                continue
            if cmd is Command.WAIT:
                if not self.ctx.lifecycle.sleep(STEP_POLL_S):
                    break
                continue
            if cmd is Command.FAIL:
                # 只报步骤事实，后果由调用方按各自语境说明（流程步=本轮中止，
                # 提前结算子步=回赶续驾）。
                self._tlog(f"步骤「{stage}」重发 {STEP_MAX_RETRIES} 次仍未落地",
                           "WARNING")
                return False
            return False
        return False

    def _pick_cards(self, phase: str) -> bool:
        """选卡直到商店自关：每轮 OCR 选最优槽点击，等关闭；没关就重选重发。

        终止条件 = 商店关闭（配额归零自动关店，源码口径），等价于全部配额选完，
        所以不数点击次数。点击可能被过渡动画吞掉（真机 2026-11-21 实测：第 2 次
        点击落在候选刷新动画尾巴上被吞，商店停在待选态）；也可能点在已选卡上
        （游戏只弹提示不改状态）——两种情况商店都不关，下一轮重选重发即可自愈，
        重发无副作用。
        """
        assert self._graph is not None
        assert self.ctx is not None
        phase_label = "第一阶段" if phase == "card1" else "第二阶段"
        self._tlog(f"选卡（{phase_label}）")
        max_picks = 1 if phase == "card1" else flow_data.CARD2_MAX_PICKS
        for _ in range(max_picks + PICK_RESEND_BUDGET):
            if not self._running:
                return False
            if not self._wait_card_anchor(want_present=True):
                self._tlog(f"「{phase}」等待内未出现选卡页", "WARNING",
                           layer="detail")
                return False
            slot = self._choose_card_slot()
            self._graph.run(f"infinite_drive.选卡.r{slot + 1}",
                            f"infinite_drive.选卡.r{slot + 1}", save=NAV_SAVE)
            if self._wait_card_anchor(want_present=False,
                                      wait_s=PICK_CLOSE_WINDOW_S,
                                      quiet_s=PICK_CLOSE_QUIET_S):
                return True
        self._tlog(f"「{phase}」重发预算内商店未关闭，本轮中止", "WARNING",
                   layer="detail")
        return False

    def _wait_card_anchor(self, *, want_present: bool,
                          wait_s: float | None = None,
                          quiet_s: float = 0.0) -> bool:
        """等选卡页锚点到达期望状态（出现 / 持续消失）；bounded，响应停止信号。

        want_present 时每拍先驱赶事件介绍页再查选卡页：页面在位就点右上角空白
        （动作节点自带锚点识别，不在位不会发出），点没生效下一拍会再次进入重发，
        直到页面消失露出选卡页——每回合必弹，主动查的成本是每拍一次紧 ROI 模板。

        want_present=False 是「持续消失」判据：锚点连续**有效未命中**达 ``quiet_s``
        才算消失（候选刷新动画会让锚点闪失 1~2s，不能算商店已关）；重见即重新起算。
        ``NOT_READY``（本次没查成）不算「不在」，重置静默起算点，不能跨越中间
        缺失的观测累计静默。``wait_s`` 是硬上限，锚点一直在位也会到期返回 False。
        """
        assert self._graph is not None
        assert self.ctx is not None
        if wait_s is None:
            wait_s = CARD_ANCHOR_WAIT_S
        deadline = time.monotonic() + wait_s
        # 「连续缺席」从**首个有效 MISS** 起算：NOT_READY 会重置起点，不能拿
        # 长时间未取得观测的间隔冒充连续负证据（单次 MISS 不能直接过门槛）。
        miss_since: float | None = None
        while True:
            if self._poll_hall(budget_s=_probe_budget(deadline)):
                return False
            if want_present and self._graph.run(_EVENT_ANCHOR, _EVENT_ANCHOR,
                                                save=NAV_SAVE):
                self._graph.run(_EVENT_DISMISS, _EVENT_DISMISS, save=NAV_SAVE)
                if not self.ctx.lifecycle.sleep(STEP_POLL_S):
                    return False
                continue
            budget = _probe_budget(deadline)
            present = self._graph.probe(_CARD_ANCHOR, budget_s=budget)
            if want_present:
                if present is ProbeOutcome.HIT:
                    return True
            elif present is ProbeOutcome.HIT:
                miss_since = None
            elif present is ProbeOutcome.NOT_READY:
                miss_since = None  # 本次没查成：不累计「连续不在」
            else:
                now = time.monotonic()
                if miss_since is None:
                    miss_since = now
                if quiet_s <= 0 or now - miss_since >= quiet_s:
                    return True   # 连续有效未命中达门槛 = 商店已关
            if not self._running or time.monotonic() >= deadline:
                return False
            if not self.ctx.lifecycle.sleep(STEP_POLL_S):
                return False

    def _choose_card_slot(self) -> int:
        """OCR 读三槽卡面名 → 按优先级表取最优槽；读不出回退默认槽。"""
        assert self.ctx is not None
        rgb = self.ctx.capture.frame_with_age()[0]
        if rgb is None:
            return flow_data.CARD_PICK_SLOT
        if self._ocr is None:
            self._ocr = RapidOcrEngine()
        names = []
        for roi in flow_data.CARD_NAME_ROIS:
            result = self._ocr.recognize(rgb, roi)
            names.append(getattr(result, "text", "") or "")
        return _best_card_slot(names)

    def _read_settlement(self) -> None:
        """读结算变动量；非录制局落一条战绩记录（看板只收程序局）。

        字段按 v2 最终结算页定（第 N 关 / 挑战结果 / 本场得分 / 过关条件 / 关卡
        进度 / 本轮总得分）；解析失败的字段显式置 None 不静默丢。**录制局**
        （record_mode，人工驾驶语料局）只落画面与手柄、不写战绩——v1 口径
        （人工/宏局不写战绩库）的延续。落库失败只告警——记录是旁路，不阻断流程。

        **读数前先清覆盖层、读数没读完不往下走**：结算页刚出现时可能还压着奖励链
        「点击屏幕继续」这类无专模板弹窗——「本场得分」标题在弹窗上方仍能命中，
        但分数区被盖住，OCR 会把「×40」读成「发40」（2026-11-23 实测）。所以先
        用文字兜底把覆盖层赶掉，再阻塞到读数稳定才返回；调用链的下一步就是点
        结算按钮，提前放行会把弹窗文本写进战绩库（见 ``_read_settlement_stable``）。

        **结算页不在位就不读**（清场后确认一次）：中断后游戏可能停在准备页，同一批
        ROI 会把准备页的文本读成得分/进度，往看板写垃圾记录；此时只告警并返回。
        读数先清空：终局判定读 ``last_settlement``，缺页时不能拿上一局的胜负冒充。
        """
        assert self.ctx is not None
        self.last_settlement = {}
        self._dismiss_settlement_overlays()
        assert self._graph is not None
        if not self._graph.run(_SETTLE_ANCHOR, _SETTLE_ANCHOR, save=NAV_SAVE):
            self._tlog("结算页不在位，跳过读数（本步没有结算画面）", "WARNING")
            return
        score_text, progress_text, stable = self._read_settlement_stable()
        self.last_settlement = {"score": score_text, "progress": progress_text}
        logger.log(f"[极速狂飙] 结算读数: 得分={score_text} 进度={progress_text}", "DEBUG")
        if not stable:
            self._tlog(f"结算读数 {SETTLE_READ_TIMEOUT_S:.1f}s 内未稳定，"
                       "按原文记录（未解析字段留空）", "WARNING")
        if self._record_mode:
            # 录制局 = 人工驾驶语料局，不进看板（v1 口径：人工/宏局不写战绩库）
            return
        self._settlement_round += 1
        try:
            entry = dashboard_store.record_settlement(
                score_text, progress_text,
                session_token=logger.session_token,
                round_no=self._settlement_round)
            dashboard_store.append(entry)
        except Exception as exc:  # noqa: BLE001 —— 记录失败不阻断流程
            self._tlog(f"结算记录落库失败: {exc!r}", "WARNING")
            return
        self.last_settlement["record"] = entry
        # 轮均用时随记录变化：重建表单声明，下一次配置读取就带新预计用时。
        try:
            _refresh_config_ui()
        except Exception as exc:  # noqa: BLE001 —— 估计值刷新是旁路，不影响流程
            self._tlog(f"预计用时刷新失败: {exc!r}", "WARNING")

    def _read_settlement_stable(self) -> tuple[str, str, bool]:
        """反复读结算页，直到相邻两拍读数一致且可解析；返回 (得分原文, 进度原文, 是否稳定)。

        结算页出现后比分先滚动、面板逐块渲染，单拍读数可以是空串、只画了一半的
        进度条，或滚动中的中间值（实测读到过 64 与「一」）。稳定判据取「两拍
        原文完全一致 + 得分/关卡/总得分都能解析」，既挡住滚动值，也挡住分批渲染。
        上限 ``SETTLE_READ_TIMEOUT_S``（页面异常时不卡死流程）；到点或收到停止
        信号返回最后一拍原文，是否稳定由第三个返回值如实交代，调用方照旧留原文。
        """
        assert self.ctx is not None
        if self._ocr is None:
            self._ocr = RapidOcrEngine()
        deadline = time.monotonic() + SETTLE_READ_TIMEOUT_S
        previous: tuple[str, str] | None = None
        last = ("", "")
        while True:
            rgb = self.ctx.capture.frame_with_age()[0]
            if rgb is not None:
                score = self._ocr.recognize(rgb, flow_data.RESULT_SCORE_ROI)
                progress = self._ocr.recognize(rgb, flow_data.RESULT_PROGRESS_ROI)
                last = (getattr(score, "text", "") or "",
                        getattr(progress, "text", "") or "")
                if _settlement_readable(*last):
                    if previous == last:
                        return last[0], last[1], True
                    previous = last
                else:
                    # 读数被新一拍的画面打断（空串/半截进度条）：从头等。
                    previous = None
            if (time.monotonic() >= deadline
                    or not self._running or not self.ctx.lifecycle.running):
                return last[0], last[1], False
            if not self.ctx.lifecycle.sleep(SETTLE_READ_POLL_S):
                return last[0], last[1], False

    @classmethod
    def read_dashboard(cls) -> dict:
        """极速狂飙战绩看板：只读结算记录，不创建模块实例。

        记录只由程序局（非录制局）产生——录制局是人工驾驶语料局，与程序外
        人工局一样不进看板。读库失败返回 warn 态兜底，不把异常抛给 sidecar
        的轮询。
        """
        try:
            return dashboard_store.read_dashboard_payload()
        except Exception as exc:  # noqa: BLE001 —— 轮询入口不得打崩数据页
            logger.log(f"[无限驾驶] 读取战绩失败: {exc!r}", "DEBUG")
            return {
                "version": dashboard_store.DASHBOARD_CONTRACT_VERSION,
                "title": "极速狂飙战绩",
                "badge": {"text": "读取失败", "tone": "warn"},
                "blocks": [{"type": "text", "text": "稍后自动重试。"}],
            }

    def _dismiss_settlement_overlays(self) -> None:
        """结算读数前清覆盖层：奖励链「点击屏幕继续」这类弹窗会盖住分数区。

        走同一个兜底（命中一次才重扫、最多两轮，弹窗可能不止一层），跳过限频：
        读数前只此一次，扫完停 0.5s 让页面落定。顺带跑大厅探测——读数前画面若
        已是大厅，标记本轮被打断，后续由失败收口按页面续跑。
        """
        assert self._graph is not None
        assert self.ctx is not None
        for _ in range(2):
            if not self._sweep_transient_popup(force=True):
                break
            if not self.ctx.lifecycle.sleep(0.5):
                break

    def _sweep_transient_popup(self, *, force: bool = False) -> bool:
        """偶发弹窗兜底（限频）：OCR 白名单扫下半屏，命中推进文案就点它；返回是否点了。

        奖励链「点击屏幕继续」、通行证升级「继续」这类偶发弹窗没有也不该逐个裁
        模板——通用解是 core advance 文案识别（启动链同款，词表真源在 core）。
        只在等待循环里按 ``ADVANCE_SWEEP_INTERVAL_S`` 限频调用：被挡住才扫，
        OCR 成本有界；黑名单挡住购买类文案，不会误点扣费按钮。

        扫之前先探大厅（失联层）：流程已不在活动内时点文案没有意义，收步交
        _run_flow 处置。``force`` 只给读数前/重开前的清场用（跳过限频）。
        """
        assert self._graph is not None
        now = time.monotonic()
        if not force and now < self._next_sweep_at:
            return False
        self._next_sweep_at = now + ADVANCE_SWEEP_INTERVAL_S
        if self._poll_hall() is not False:
            # 已失联（True）或这次大厅查询没查成（None）：都不点推进文案。
            return False
        return bool(self._graph.run(_ADVANCE_DISMISS, _ADVANCE_DISMISS, save=NAV_SAVE))

    def _poll_hall(self, *, budget_s: float | None = None) -> bool | None:
        """失联层判据：True = 大厅在位，False = 有效确认不在，None = 本次没查成。

        只读 probe（不点、不导航、不开调试段）；命中后调用方的等待循环立刻收步，
        不再耗重发预算，续跑统一由 _run_flow 的失败收口按页面路由。入口链第 0 步
        不探测——那一步本来就在大厅，探了没有新信息。

        未知（None）不构成失联证据，也不构成「还在流程内」的证据；调用方不得借
        它点清场、重发、退大厅或重开，只能按各自的等待预算处理。
        """
        if self._hall_reset:
            return True
        if self._stage_index <= 0:
            return False
        assert self._graph is not None
        now = time.monotonic()
        if now < self._next_hall_at:
            # 限频窗口内没有新观测：复用最近一次结论。从未查过或上次未知时
            # 返回 None，不能把「没查」当成「有效确认不在」去驱动清场动作。
            return self._last_hall
        self._next_hall_at = now + HALL_PROBE_INTERVAL_S
        outcome = self._graph.probe(_HALL_ANCHOR, budget_s=budget_s)
        if outcome is ProbeOutcome.NOT_READY:
            self._last_hall = None
            return None
        if outcome is ProbeOutcome.MISS:
            self._last_hall = False
            return False
        self._hall_reset = True
        self._last_hall = True
        return True

    def _settle_ends_run(self) -> bool | None:
        """结算步落点是活动页 = 本局终局（挑战失败，或本轮关卡跑满后点「结束」）。

        结算页右下按钮在晋级与终局两态下图形相同（圆圈 + 箭头），只有右侧文案从
        「下一关」变成「结束」——模板分不出，也不该为此裁文字模板：点击动作完全
        一样，区别只在落点。所以判据取落点：晋级落到下一关准备页；终局点「结束」
        回活动页（模式页），游戏自动把本轮进度归零，不需要再走放弃。胜负只用于
        日志：结算进度到头且达标 = 本轮跑满，其余（含读数缺失）= 挑战失败或胜负面
        未解析。分母取结算页进度条读数，不写死关数。

        返回三态：True = 确认终局，False = 确认仍在活动内（晋级），None = 有界
        重查后仍未取得落点证据。调用方不得把 None 当晋级继续开下一轮。
        """
        assert self._graph is not None
        assert self.ctx is not None
        mode = self._graph.probe(_MODE_ANCHOR)
        if mode is ProbeOutcome.NOT_READY:
            # 本次没查成不能当终局证据，也先别按「还在活动内」继续：有界重查。
            deadline = time.monotonic() + SETTLE_END_RECHECK_TIMES * SETTLE_END_RECHECK_GAP_S
            for _ in range(SETTLE_END_RECHECK_TIMES):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if not self.ctx.lifecycle.sleep(min(SETTLE_END_RECHECK_GAP_S, remaining)):
                    return None
                budget = _probe_budget(deadline)
                mode = self._graph.probe(_MODE_ANCHOR, budget_s=budget)
                if mode is not ProbeOutcome.NOT_READY:
                    break
        if mode is ProbeOutcome.NOT_READY:
            self._tlog("终局落点重查后仍未取得结果，本轮中止以免把未知当晋级",
                       "WARNING")
            return None
        if mode is not ProbeOutcome.HIT:
            return False
        rec = self.last_settlement.get("record")
        rec = rec if isinstance(rec, dict) else {}
        level, total = rec.get("level"), rec.get("level_total")
        where = (f"第 {level}/{total} 关"
                 if isinstance(level, int) and isinstance(total, int) else "结算")
        if (rec.get("cleared") is True and isinstance(level, int)
                and isinstance(total, int) and level >= total):
            self._tlog(f"{where}通关，本轮结束", "INFO", layer="report")
        elif rec.get("cleared") is False:
            self._tlog(f"{where}挑战失败，本轮结束", "WARNING", layer="report")
        else:
            # 结算页在位但胜负面读不出：流程仍可继续，轮卡按 warning 收。
            self._round_win_unknown = True
            self._tlog(f"{where}已结算，胜负未识别", "WARNING", layer="report")
        self._current_level = 0
        return True

    def _resume_from(self, stage: str) -> int | None:
        """失败收口：按当前页面把流程接回去；认不出页面返回 None（交回中止）。

        路由只负责「回到流程里」——进度正确性交给准备页的关卡规则（超目标即放弃
        归零），所以这里不再假设必须回大厅。连续恢复按次数设上限（一轮正常走完
        清零），服务端持续异常时不空转。回到活动入口/模式页时先让画面停稳并清一遍
        迟到弹窗——它们会挡住入口点击。

        停止在途不得续跑：停止造成的中断与页面异常共用这个入口，但契约相反——
        前者必须就地收束；路由回去会在停止受理完成后向框架投全新任务（继续操作
        游戏），并把收尾等待拖到超时。返回 None 交回调用方中止，不计恢复次数。

        三层顺序：异常层先清一次挡住按钮的偶发弹窗（推进型文字兜底，语义是
        「让原流程继续」），再按页面探针路由；崩溃层页面完全认不出时，用退出类
        控件往回退，回到大厅就把流程重置到入口链重跑。
        """
        if not self._alive():
            return None
        if self._resume_attempts >= RESUME_MAX:
            self._tlog(f"「{stage}」中断，连续恢复已达 {RESUME_MAX} 次，停止运行",
                       "ERROR")
            return None
        assert self._graph is not None
        # 异常层：弹窗盖住按钮时探针看到的仍是弹窗，直接路由会误判「认不出页面」，
        # 所以先清一次（推进型兜底点完是原流程继续，方向正确）。
        self._sweep_transient_popup(force=True)
        route: tuple[int, str] | None = None
        unknown = False
        for node, index, label in _RESUME_ROUTES:
            outcome = self._graph.probe(node)
            if outcome is ProbeOutcome.HIT:
                route = (index, label)
                break
            if outcome is ProbeOutcome.NOT_READY:
                unknown = True
        if route is None and unknown:
            # 有页面查询没取得结果：既不能按未知页面退大厅（会把真异常掩盖成
            # 「页面认不出」），也不能猜一个后续步骤重开。交回调用方中止。
            self._tlog(f"「{stage}」中断，页面查询未取得结果，本次不续跑也不退大厅",
                       "WARNING")
            return None
        if route is None:
            # 崩溃层：页面已经认不出来，只能往回退；回到大厅等于重置流程。
            if not return_to_hall(self._graph, _HALL_ANCHOR):
                self._tlog(f"「{stage}」中断，页面无法识别、退大厅失败，停止运行",
                           "ERROR")
                return None
            route = (0, "大厅（退路）")
        index, label = route
        self._resume_attempts += 1
        self._hall_reset = False
        self._next_hall_at = 0.0
        self._last_hall = None
        self._tlog(f"「{stage}」中断（当前页：{label}），从该页续跑"
                   f"（第 {self._resume_attempts}/{RESUME_MAX} 次）", "WARNING")
        if index in (0, LOOP_START_INDEX):
            if self.ctx is not None:
                self.ctx.lifecycle.sleep(RESUME_SETTLE_S)
            self._graph.run(_ADVANCE_DISMISS, _ADVANCE_DISMISS, save=NAV_SAVE)
            self._next_sweep_at = time.monotonic() + ADVANCE_SWEEP_INTERVAL_S
        return index

    def _read_level(self) -> int | None:
        """读准备页「第N关」横幅，返回关卡号；读不出返回 None（调用方按超目标处理）。"""
        assert self.ctx is not None
        if self._ocr is None:
            self._ocr = RapidOcrEngine()
        try:
            rgb = self.ctx.capture.frame_with_age()[0]
            if rgb is None:
                return None
            result = self._ocr.recognize(rgb, flow_data.LEVEL_BANNER_ROI)
        except Exception as exc:  # noqa: BLE001 —— 读数失败走安全侧（转放弃），不拖垮流程
            self._tlog(f"关卡号读数失败: {exc!r}", "WARNING")
            return None
        return parse_int(getattr(result, "text", "") or "")

    def _target_score(self) -> int:
        """本关目标分：按准备页读出的关卡号查表（真源 flow_data.PVE_STAGE_TARGETS）。"""
        return flow_data.PVE_STAGE_TARGETS.get(self._current_level,
                                               flow_data.PVE_STAGE_TARGETS[1])

    def _score_above_target(self, frame) -> bool:
        """OCR 驾驶页比分，判「已超本关目标分」（提前结算触发判据）。

        目标分真源是 flow_data.PVE_STAGE_TARGETS（一关两阶段整关累计，阶段1/2 共用
        同一目标），按当前关卡查表。读不出 / 解析失败一律 False：分数只增不减，
        晚一拍触发没有损失；读数区域右缘收在头像之前，目标分框（在区域外）与头像
        都不进读数。OCR 异常只告警一次并停用触发——判据是省时旁路，绝不拖垮驾驶循环。
        """
        if self._score_trigger_disabled:
            return False
        try:
            if self._ocr is None:
                self._ocr = RapidOcrEngine()
            result = self._ocr.recognize(frame, self._score_roi)
        except Exception as exc:  # noqa: BLE001 —— 读数不可用即停用触发，不终止驾驶
            self._score_trigger_disabled = True
            self._tlog(f"比分读数不可用，本次运行停用提前结算: {exc!r}", "WARNING")
            return False
        value = parse_int(getattr(result, "text", "") or "")
        return value is not None and value > self._target_score()

    def _run_early_exit(self) -> bool:
        """提前结算序列：齿轮 → 设置页退出 → 确认框确认，落地过关结算页。

        分数超目标后的省时路径：中途退出按当前分数立即结算本关（游戏机制见
        RULES.md §0.5）。各步走 _run_step 的落地确认与重发（落地页已在位时免点，
        覆盖「今日不再提示」跳过确认框直达结算页的情形）。任一步没落地先回赶
        （确认框点取消 / 设置页点继续）回到驾驶——分数只增不减，触发稍后自然
        再次成立；结算页之后的链路由流程表照常接手。
        """
        assert self._graph is not None
        for stage, node in (("提前结算·齿轮", _EXIT_GEAR),
                            ("提前结算·退出", _EXIT_LEAVE),
                            ("提前结算·确认", _EXIT_CONFIRM)):
            if self._run_step(node, stage):
                continue
            self._dismiss_exit_pages()
            return False
        self._tlog(f"分数超目标（{self._target_score()}），提前结算")
        return True

    def _dismiss_exit_pages(self) -> None:
        """提前结算中途失败的回赶：确认框在位点取消、设置页在位点继续，回驾驶。

        回赶后无论落回驾驶页还是停在别页，驾驶循环都按 HUD 在位与否走既有分支；
        两处锚点都不在位（转场中间帧）就不点击，等下一拍状态落定。
        """
        assert self._graph is not None
        if self._graph.run(_EXIT_DIALOG_ANCHOR, _EXIT_DIALOG_ANCHOR, save=NAV_SAVE):
            self._graph.run(_EXIT_CANCEL, _EXIT_CANCEL, save=NAV_SAVE)
        if self._graph.run(_SETTINGS_ANCHOR, _SETTINGS_ANCHOR, save=NAV_SAVE):
            self._graph.run(_EXIT_RESUME, _EXIT_RESUME, save=NAV_SAVE)

    def _drive(self, phase: str) -> bool:
        """程序驾驶只在新鲜的驾驶画面上出杆；转场先归还手柄，再处理页面。"""
        assert self._graph is not None
        assert self.ctx is not None
        label = "录制采集" if self._record_mode else _DRIVE_MODES[self._drive_mode]
        phase_label = "第一阶段" if phase == "p1" else "第二阶段"
        self._tlog(f"驾驶（{phase_label}，{label}）")
        end_node = _DRIVE_END[phase]
        deadline = time.monotonic() + _DRIVE_DURATION[phase] + flow_data.DRIVE_END_MARGIN_S
        driver = self._lane_drive
        started = False
        last_hud_at = time.monotonic()
        hud_fid = None
        hud_visible = False
        pad = None
        # 提前结算触发状态：0 起算 = 首个驾驶拍即读一次；连续达标计数
        last_score_check = 0.0
        score_streak = 0
        dbg = None if self._record_mode else self._begin_debug_view(phase)
        try:
            with ExitStack() as lease:
                while self._running and self.ctx.lifecycle.running:
                    tick = time.monotonic()
                    if tick >= deadline:
                        self._tlog(f"驾驶 {phase} 超时未见结束信号", "WARNING",
                                   layer="detail")
                        return False
                    fresh = False
                    dbg_snap = None
                    if not self._record_mode:
                        frame, fid, ts_ns, age_ms = self.ctx.capture.frame_with_age()
                        fresh = frame is not None and age_ms <= _MAX_DRIVE_FRAME_AGE_MS
                        if dbg is not None and fresh:
                            # 驾驶侧观测/决策在 steer 之后补进快照再入队；不在
                            # 驾驶画面上的帧只有帧信息，叠加图显式标「无决策」。
                            dbg_snap = {"fid": fid, "ts_ns": ts_ns,
                                        "age_ms": age_ms}
                        if fresh and fid != hud_fid:
                            hud_fid, hud_visible = fid, drive_hud_visible(frame)
                        if fresh and hud_visible:
                            last_hud_at = tick
                            if pad is None:
                                pad = lease.enter_context(self.ctx.gamepad.acquire())
                            if driver is not None and not started:
                                started = True
                                if phase == "p1" and not self._switch_drive_view(pad):
                                    return False
                                driver.begin(settle_s=_CAMERA_SETTLE_S if phase == "p1" else 0.0)
                            steer = 0.0 if driver is None else driver.steer(frame, fid, ts_ns)
                            if dbg_snap is not None and driver is not None:
                                dbg_snap["drive"] = driver.debug_snapshot()
                            if not self._running or not self.ctx.lifecycle.running:
                                return False
                            pad.left_joystick(x_value=round(steer * 32767))
                            pad.right_trigger(value=_DRIVE_THROTTLE if driver is None else _AUTO_DRIVE_THROTTLE)
                            pad.update()
                            if dbg_snap is not None and dbg is not None:
                                dbg.tick(frame, dbg_snap)
                            # 同步 OCR 可能跨过一个控制拍，只在松杆时读分。
                            if steer == 0.0 and tick - last_score_check >= _SCORE_CHECK_INTERVAL_S:
                                last_score_check = tick
                                if self._score_above_target(frame):
                                    score_streak += 1
                                else:
                                    score_streak = 0
                                if score_streak >= _EARLY_EXIT_CONFIRM_READS:
                                    # 连续达标：松杆走退出序列；成了就地交棒，
                                    # 没成回赶续驾（分数只增，触发会再次成立）。
                                    lease.close()
                                    pad = None
                                    if driver is not None:
                                        driver.release()
                                    if self._run_early_exit():
                                        if phase == "p1":
                                            self._p1_settled_early = True
                                        return True
                                    score_streak = 0
                            if not self.ctx.lifecycle.sleep(max(0.0, DRIVE_TICK_S - (time.monotonic() - tick))):
                                return False
                            continue

                    if dbg_snap is not None and dbg is not None:
                        # 非驾驶画面（转场/遮挡/等结束信号）：仍然出图，
                        # 叠加图按「本帧无决策快照」表达，不沿用上一拍。
                        dbg.tick(frame, dbg_snap)
                    if pad is not None:
                        lease.close()
                        pad = None
                        if driver is not None:
                            driver.release()
                    if not self._record_mode and tick - last_hud_at < _DRIVE_HUD_GAP_S:
                        # 短暂遮挡先归还手柄，快速等回驾驶画面，避免在赛道上启动 OCR。
                        if not self.ctx.lifecycle.sleep(DRIVE_TICK_S):
                            return False
                        continue
                    if self._record_mode or fresh:
                        # 驾驶控制链不声明存盘：这里只是判结束信号，画面已由调试
                        # writer / 录制器按 10fps 取证；再声明会与它们双写同一段。
                        if self._graph.run(end_node, end_node):
                            return True
                        self._sweep_transient_popup()
                        if self._hall_reset:
                            return False
                    if not self.ctx.lifecycle.sleep(STEP_POLL_S):
                        return False
                return False
        finally:
            if dbg is not None:
                dbg.stop("chain_end")
                self._finish_debug_segment(dbg.dir)

    def _switch_drive_view(self, pad) -> bool:
        """短按右肩键切视角，中途停止也释放按键。"""
        assert self.ctx is not None
        button = _camera_button()
        pad.press_button(button)
        try:
            pad.update()
            return self.ctx.lifecycle.sleep(0.06)
        finally:
            pad.release_button(button)
            pad.update()
