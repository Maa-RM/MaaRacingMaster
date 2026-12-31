#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跳转图：把「大厅 → 模块入口页」这类页面跳转交给 MAA Pipeline 跑。

设计只有三条：
  1. 地图（节点/边/阈值/ROI）写在 pipeline JSON 里，不写在 Python 里；
  2. 框架负责跑图循环（截图-识别-动作-走边-超时重试），我们只提供识别与动作桥：
       MaaRM_Template  识别：在宿主帧上找模板，把命中框交给框架
       MaaRM_Ocr       识别：roi 内 OCR 分块按文案取块（透明底/换肤锚点用）
       MaaRM_Click     动作：把命中框中心交给 core.clicker.Clicker（自动按
                     click_mode 分派 前台鼠标 / 后台手柄导航+A / 意图不确认）
  3. 目标坐标永远来自识别框，不来自代码里写死的百分比。

于是新增一个活动模块的导航 = 写一份 pipeline 真源（见下），不需要再写一遍
导航匹配代码；游戏把入口挪了位置 = 换模板图或改 roi，不需要动 Python。

导航真源（v4，P4b 收口形态）：
    页面/锚点/入口链/出价策略等一切导航地图 → 两份真源
        plugins/<id>/resources/pipeline/<id>*.json             模块图（含本模块的入口链与页面锚点）
        plugins/<id>/resources/policy/<id>.policy.json          感知规格+决策规则+执行资产
        core/resources/pipeline/default_pipeline.json           跨模块共享默认值（maafw 5.12.3 无
            原生套用机制，由 _post_pipeline_merged 在 post 前以 Python 侧套用；
            见 _load_shared_defaults）。共用链节点目录仍按存在性预留：出现真共用
            链时再建，见下"分层红线"
    分层红线（truth 校验器第 7 条机检）：协议层节点名全城唯一、没有命名空间，
    所以 core 与 plugin 的"分离"只能靠**引用方向单向**守住——core 不得占用也不得
    引用 `<module>.` 节点名，业务层的边由业务层自己声明。把通用知识放进 core 是
    抽象，把某个模块的入口链放进 core 是过早抽象（本项目曾因此让 core 抄了三份
    同一张"全页面清单"，2026-09-10 归位）。
    检测侧（`DetectionPlan`）绝不并入共用锚点：运行时阶段检测只扫 policy.json
    装配的模块自有锚点集，共用图节点不进每帧检测环——共用锚点无 `order`（默认
    `stage_priority=1000`），一旦并入会在局内帧抢先短路、破坏逐帧等价回归。
    图节点经 MaaFW Resource 原生执行；数据面由各插件在 Python 侧自行装载。
    校验走 `tools/pipeline/truth.py`。

本文件提供 MAA Pipeline 执行通路（`Resource.post_pipeline` + 自定义识别/动作桥）
与 `NavGraph` 跳转图宿主；v4 常驻图宿主已随鉴宝插件退役删除（历史见 git）。
新模块接入导航请走上面的 v4 真源，不要再另建一套手写入口链。

资源一律留在程序目录内（便携包解压在哪资源就在哪），不往 C 盘复制。
"""
from __future__ import annotations

import dataclasses
import json
import shutil
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from enum import Enum
from pathlib import Path

from maa.controller import CustomController
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.resource import Resource
from maa.tasker import Tasker

from maaracing_master.core.advance import (
    RECOGNIZER_NAME as ADVANCE_NAME,
)
from maaracing_master.core.advance import (
    AdvanceRecognizer,
)
from maaracing_master.core.clicker import Clicker
from maaracing_master.core.logger import logger
from maaracing_master.core.ocr import clamp_zone, get_det_engine
from maaracing_master.core.pipeline_logger import PipelineLogger
from maaracing_master.core.template_match import (
    color_assert_ok,
    cursor_box_norm,
    find_any_cs,
    load_template,
    occlusion_ratio,
    strip_ext,
)
from maaracing_master.core.text_blocks import TIE_ABSTAIN, TIE_BIGGEST, select
from maaracing_master.core.window_utils import is_foreground

# core 自带资源根（stick_speed_model.json 也在这，不新开目录约定）
CORE_RES_DIR = Path(__file__).resolve().parent / "resources"

# `NavGraph.run` 完成轮询的自适应间隔（秒）：起步 1ms，按 ×2 退避到 20ms 上限。
# **为什么不是固定值**：调用者里有**毫秒级完成**的图——speedrush 门控每 0.5s 复查一次
# 驾驶页锚点（单节点模板匹配）。原先固定 `sleep(0.2)` 会在任务已经完成后仍空等满 200ms，
# 使每次调用不低于 200ms；实测它给该域驾驶主循环每 0.5s 插进一次 130~250ms 的停顿，
# 把主循环压到 15.3Hz、帧间隔 P95 达 200ms（历史驾驶域实测事实）。
# 退避上限 20ms 兜住 CPU：多秒级的长图按 50 次/秒轮询状态，代价可忽略。
RUN_POLL_MIN_S = 0.001
RUN_POLL_MAX_S = 0.02

# 点击后「条件等待」的轮询间隔（秒）。只在 wait_after_ms 上限内生效，最多约
# 2000/50=40 次单 ROI 模板匹配；不是「等按钮出现」的地板，那是框架 rate_limit 的事。
CLICK_SETTLE_POLL_S = 0.05

# 停止后等框架收摊的上限：binding 的 Job.wait() 无超时参数，框架一旦卡住就是
# 「停止中」永远不结束。宁可超时后照常收尾（并留 WARNING 供定位），也不无限等。
STOP_SETTLE_TIMEOUT_S = 10.0

# 画面静止的告警阈值：WGC 按内容变化出帧，加载页/后台暂停时画面可以长时间
# 不变、帧龄持续增长——这不是采集坏了。只有 frame=None（采集器已停/未启动）
# 才是基础设施故障；静止帧继续复用，由步骤总时限兜底。
FRAME_STATIC_WARN_MS = 2000.0
_CAPTURE_STALE_DIAGNOSTIC = "capture_stale"

# ---- 桥识别器的缺省参数（**与原生同名键的默认值不同，这是有意为之**）----
# 原生：TemplateMatch.threshold 0.7 / ColorMatch.method 4(RGB) / ColorMatch.connected false
# / OCR.threshold 0.3；桥：0.75 / 40(HSV) / true / min_score 0.5。
# 为什么不改齐：真源里仍有大量节点靠缺省值工作（文字识别 15 个节点全部没写置信度下限），
# 改默认等于一次性改掉这些节点的判定条件，属静默变更——比"默认值和原生不一样"更危险。
# 代价是迁移/对照时必须显式写全参数：数值差异由 `tests/test_nav_bridge_defaults.py`
# 锁住，差异表见 MAAFW_GUIDE §5.3。
DEFAULT_TEMPLATE_THRESHOLD = 0.75
DEFAULT_GUARD_THRESHOLD = 0.75
DEFAULT_SETTLE_THRESHOLD = 0.8
DEFAULT_COLORMATCH_METHOD = 40
DEFAULT_COLORMATCH_CONNECTED = True
DEFAULT_OCR_MIN_SCORE = 0.5

# 导航段（`run` 压的 nav 段）的**存盘**采样频率（Hz）。
#
# 为什么与 `RUN_SAMPLE_HZ` 分开：默认 10Hz 是「调试流整体采样率」，对启动链这种
# 几十秒的长段够用；但模块的 UI 导航一局有几十段、每段一两秒，10Hz 会落出上千张
# 图。3Hz 足够看清「按钮在不在、页面切没切」，体量降到约三分之一。
# **只作用于 save（落盘）**，`peep_fps` 仍取默认——面板预览要跟手，不受此限。
NAV_SAVE_FPS = 3.0

# 只读页面识别（`NavGraph.probe`）的入口与期限。
#
# 入口节点不落真源：用 `post_task(entry, pipeline_override)` 现建一个恒命中节点
# （A0 实测：override 可以创建未注册节点，且 `custom_action_param` 必须传 dict，
# 传字符串会被二次编码）。这样导航图里不会多出一个与业务无关的节点。
PROBE_ENTRY = "MaaRM_Probe.Entry"
PROBE_ACTION_NAME = "MaaRM_Probe"

# 一次只读识别的等待上限（秒）。离线实测单次中位 437ms，主要开销在框架任务
# 调度而不是模板匹配本身；取 1.0s 给慢帧留余量。**这是保守初值，待 A6 实机
# 标定**——它直接决定最坏情况下主循环被占多久。
PROBE_BUDGET_S = 1.0

# 超时后等框架收摊的上限（秒）。不能用 `STOP_SETTLE_TIMEOUT_S`（10s）：那会把
# 一次查询的超时变成十秒级停顿，正好踩中「别把重试次数耗光」的底线。
PROBE_SETTLE_TIMEOUT_S = 2.0


def _wait_job_settled(job, timeout_s: float | None = None) -> bool:
    """等任务句柄结束（带上限）。返回是否在期限内结束。

    上限在调用时取模块常量（不写成默认参数）：默认参数在定义时绑定，改常量
    对它无效——调试/测试里想缩短期限时会静默失效。
    """
    if job is None:
        return True
    if timeout_s is None:
        timeout_s = STOP_SETTLE_TIMEOUT_S
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            if job.done:
                return True
        except Exception:  # noqa: BLE001 —— 句柄失效按已结束处理，收尾不得被它卡死
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(RUN_POLL_MAX_S)


RECOGNIZER_NAME = "MaaRM_Template"
OCR_RECOGNIZER_NAME = "MaaRM_Ocr"
COLOR_RECOGNIZER_NAME = "MaaRM_ColorMatch"
ACTION_NAME = "MaaRM_Click"


class ProbeOutcome(str, Enum):  # noqa: UP042 —— StrEnum 会改变 str()/format() 的输出形态，非等价整理，另案评估
    """只读页面识别的三态结果。

    `HIT` / `MISS` 只由**一次完成的识别**给出：命中，或有效未命中。
    `NOT_READY` 表示本次没有取得可用结果——停止收摊、无回执、桥异常、
    缺帧、模板不可读。把它当 miss 会让上层把「查不了」误读成「页面不在」，
    进而空耗步级重试次数或触发错误退路。
    """

    HIT = "hit"
    MISS = "miss"
    NOT_READY = "not_ready"


class _ProbeRecord:
    """一次只读识别的结果记录（按 probe_id 索引）。

    状态机只有三条边：pending → completed（桥提交）、pending → stale（超时失效）。
    `stale` 记录是墓碑：桥的迟到回写会因状态不符被丢弃，绝不重建、绝不覆盖。
    `completed` 记录携带三态结论：`hit` 是有效命中、`miss` 是有效未命中，
    `not_ready` 表示本次没有取得可用证据（无识别详情、桥异常、模板不可读）。
    """

    __slots__ = ("status", "outcome", "error")

    def __init__(self) -> None:
        self.status = "pending"
        self.outcome: ProbeOutcome | None = None
        self.error = ""
# 输入原语：固定坐标点击 / 手柄按键——识别框帮不上的两种场合（唤醒点、页面回退）。
INPUT_ACTION_NAME = "MaaRM_Input"


def _parse(raw: str) -> dict:
    """框架传进来的节点参数是 JSON 字符串，坏数据按空参数处理（图会走 on_error）。"""
    try:
        val = json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        return {}
    return val if isinstance(val, dict) else {}


def _no_readable_template(stats: dict) -> bool:
    """本次匹配是否一个模板都没读到（`find_any_cs` 的 stats 出参）。

    全候选不可读时不能把「没有识别依据」当作有效未命中：页面状态仍未知。
    """
    return bool(stats.get("requested")) and not stats.get("loaded")


def _recognizer_error(detail) -> str:
    """从框架识别详情里取识别器自报的数据错误（截图失败 / 无识别依据 / 模板不可读）。

    真实 SDK 的层次：``RecognitionDetail.best_result`` 是
    ``CustomRecognitionResult``，自定义识别返回的 dict 在它的 ``detail`` 上；
    And/Or 的 ``best_result`` 是 ``OrRecognitionResult(sub_results=[...])``，
    错误藏在子识别详情里。``RecognitionDetail`` 自身没有 ``detail`` 字段——单测里
    的 MagicMock 会凭空提供任意属性，不能拿它当形状依据。``raw_detail`` 是兜底：
    某些版本把自定义详情直接留在原始 JSON 上。
    """
    seen: set[int] = set()
    stack: list = [detail]
    while stack:
        item = stack.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        inner = getattr(item, "detail", None)
        if isinstance(inner, dict):
            err = inner.get("error")
            if err:
                return str(err)
        if isinstance(item, dict):
            stack.extend(item.values())
            continue
        if isinstance(item, (list, tuple)):
            stack.extend(item)
            continue
        # 只遍历框架的结果对象：MagicMock 的任意属性会返回新的子 mock，
        # 无形状也无限深；dataclass 是 SDK 结果类型的可靠边界。
        if not dataclasses.is_dataclass(item):
            continue
        for attr in ("best_result", "all_results", "filtered_results", "sub_results"):
            value = getattr(item, attr, None)
            if isinstance(value, (list, tuple)):
                stack.extend(value)
            elif value is not None:
                stack.append(value)
        raw = getattr(item, "raw_detail", None)
        if isinstance(raw, dict):
            err = raw.get("error")
            if err:
                return str(err)
        elif isinstance(raw, list):
            stack.extend(raw)
    return ""


def _frame_bgr(graph: NavGraph, argv):
    """取一帧并统一到 **BGR**（ndarray）；取不到可用帧返回 None。

    两条取景路径的色标只在这一个边界统一，三个识别器都走这里：
      - `argv.image` 是框架注入帧，契约就是 BGR（见 `NavGraph.probe_frame`），原样返回；
      - 缺帧时回退 `graph.frame()` → `ctx.capture.screenshot()`，那是 WGC 中心缓存的
        **RGB** 帧，转一次成 BGR。
    回退帧如果直接当 BGR 用（历史写法），红蓝会互换；而这个回退路径本身就是「框架
    没注入帧」的少见情形，多一次通道置换（无损）换掉一个色标歧义是划算的。

    空帧判据按**尺寸**而不是 `is None`：上游没有帧时给的是 `(0,0,3)` 空数组。
    """
    frame = getattr(argv, "image", None)
    if frame is not None and getattr(frame, "size", 0) > 0:
        return frame
    frame = graph.frame()
    if frame is None or getattr(frame, "size", 0) <= 0:
        return None
    import cv2

    return cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)


class TemplateRecognizer(CustomRecognition):
    """识别桥（v4 参数面）：MaaRM_Template 的引擎实现，编排 template_match 引擎件。

    节点参数（契约见 core/bridge_contract.py 的 MaaRM_Template 声明；编辑器 schema 由它生成）：
        rect           [x0,y0,x1,y1] 归一化搜索区
        templates      ["x.png"] 主模板
        threshold      匹配下限（缺省 0.75）
        arbitration    {"template_thresholds": {名: 阈}} 逐模板阈值（互斥模板族）
        guard          {"templates","rect","threshold"?} 保险丝（自包含：守卫模板命中才允许本节点命中）
        colorspace     rgb | gray（默认 rgb；gray = 双方转亮度单通道）
        color_assert   {"rect": 命中框内归一化子矩形, "hue": [lo,hi]} 色相校验
        mask_cursor    true 时启用光标遮挡过滤（P4c 起 cursor_pos_provider 已由
                       桥宿主接线：手柄导航器最近识别位；手柄未绑定/real 模式
                       返回 None 即按无光标处理。各节点是否开启按遮挡证据标定）
        max_occlusion  命中框被光标覆盖占比上限（默认 0.4）

    帧源：优先 argv.image（WgcapController 注入帧，BGR）；缺省回退
    graph.frame()（ctx.capture 直读）。
    """

    def __init__(self, graph: NavGraph, *, cursor_pos_provider=None):
        super().__init__()
        self._graph = graph
        self._cursor_pos_provider = cursor_pos_provider  # () -> (cx, cy) 归一化 | None
        # 「识别未命中」按**边沿**记录：常驻图里没被命中的节点每帧都会走失败分支，
        # 逐帧打就是稳态重复（实测单个常驻锚点每帧一条，占运行日志大头）。
        # 只在「从未命中 → 未命中」那一刻记一次，命中后清位以便下次再记。
        self._miss_nodes: set[str] = set()
        # 模板全不可读按节点边沿报：配置坏了每帧都会到这里，逐帧打就是稳态重复。
        self._unreadable_nodes: set[str] = set()

    def analyze(self, context, argv):
        p = _parse(argv.custom_recognition_param)
        frame = _frame_bgr(self._graph, argv)
        if frame is None:
            return self.AnalyzeResult(box=None, detail={"error": "截图失败"})
        import cv2
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)  # 取景边界已统一为 BGR，这里只转一次
        self._graph._last_frame = frame
        H, W = rgb.shape[:2]

        names = [n for n in p.get("templates", []) if isinstance(n, str) and n]
        guard = p.get("guard") or {}
        if not names:
            if not guard.get("templates"):
                self._graph._log(f"[v4] 节点「{argv.node_name}」无 templates 且无 guard，判为识别失败", "ERROR")
                return self.AnalyzeResult(box=None, detail={"error": "无识别依据"})
            names = [strip_ext(n) for n in guard["templates"]]  # point：识别 = guard 模板
        g_rect = guard.get("rect")
        # 搜索区：point 模式用 guard 区（识别对象是守卫模板）；template 模式用 rect
        s_rect = (g_rect if (g_rect and not p.get("templates")) else p.get("rect")) or (0, 0, 1, 1)

        x1, y1, x2, y2 = s_rect
        roi = (int(x1 * W), int(y1 * H), int((x2 - x1) * W), int((y2 - y1) * H))
        arb = (p.get("arbitration") or {}).get("template_thresholds") or None
        stats: dict = {}
        box, score, hit_name = find_any_cs(
            rgb, names, self._graph.image_dirs,
            colorspace=p.get("colorspace", "rgb"),
            threshold=float(p.get("threshold", DEFAULT_TEMPLATE_THRESHOLD)),
            thresholds=arb, roi=roi, stats=stats)
        if box is None:
            if _no_readable_template(stats):
                # 全候选都读不到：框架跑完了一次识别，但没有产生可用的负证据。
                # 探针据此归 NOT_READY，不能把「模板缺失」当成「页面不在」。
                if argv.node_name not in self._unreadable_nodes:
                    self._unreadable_nodes.add(argv.node_name)
                    self._graph._log(f"[v4] 「{argv.node_name}」模板全部不可读"
                                     f"（{names}），本次未取得识别依据", "ERROR")
                return self.AnalyzeResult(box=None, detail={"error": "模板不可读"})
            name = argv.node_name
            self._graph._publish_nav(name, phase="miss", score=float(score))
            if name not in self._miss_nodes:
                # 边沿触发：只在进入「未命中」时记一次（常驻图里未被命中的节点
                # 每帧都会到这里，逐帧打属稳态重复）。命中后清位，便于下次再记。
                self._miss_nodes.add(name)
                self._graph._log(f"[v4] 「{name}」识别未命中（ROI 内最高分 "
                                 f"{score:.3f}，模板 {names}）", "DEBUG")
            return self.AnalyzeResult(box=None, detail={"score": round(score, 3)})
        self._miss_nodes.discard(argv.node_name)
        self._unreadable_nodes.discard(argv.node_name)

        if guard.get("templates") and p.get("templates"):
            # template+guard：主命中后守卫必须同帧命中（保险丝）；point 的识别
            # 本身就是 guard 模板，无需重复校验。
            gx1, gy1, gx2, gy2 = g_rect or (0, 0, 1, 1)
            g_roi = (int(gx1 * W), int(gy1 * H), int((gx2 - gx1) * W), int((gy2 - gy1) * H))
            g_box, _gs, _gn = find_any_cs(
                rgb, [strip_ext(t) for t in guard["templates"]], self._graph.image_dirs,
                colorspace=p.get("colorspace", "rgb"),
                threshold=float(guard.get("threshold", DEFAULT_GUARD_THRESHOLD)), roi=g_roi)
            if g_box is None:
                self._graph._log(f"[v4] 「{argv.node_name}」主命中但守卫未同帧出现（保险丝）", "DEBUG")
                return self.AnalyzeResult(box=None, detail={"blocked_by": "guard"})

        if p.get("color_assert"):
            ca = p["color_assert"]
            if not color_assert_ok(rgb, box, ca["rect"], ca["hue"]):
                self._graph._log(f"[v4] 「{argv.node_name}」命中但色相断言未过", "DEBUG")
                return self.AnalyzeResult(box=None, detail={"blocked_by": "color_assert"})

        if p.get("mask_cursor") and self._cursor_pos_provider is not None:
            pos = self._cursor_pos_provider()
            if pos is not None:
                cbox = cursor_box_norm(pos[0], pos[1], frame_w=W, frame_h=H)
                ratio = occlusion_ratio(box, cbox)
                if ratio > float(p.get("max_occlusion", 0.4)):
                    self._graph._log(f"[v4] 「{argv.node_name}」命中框被光标遮挡 {ratio:.0%}，拒绝", "DEBUG")
                    return self.AnalyzeResult(box=None, detail={"blocked_by": "cursor",
                                                                "occlusion": round(ratio, 2)})

        self._graph._publish_nav(argv.node_name, phase="hit", template=hit_name,
                                 score=float(score), box=box)
        return self.AnalyzeResult(
            # MaaFW rect 契约 = (x, y, w, h)（框架按此归一/裁剪，越界会 clip）；
            # 内部匹配全程 (x1,y1,x2,y2)，只在框架边界转换。
            box=(box[0], box[1], box[2] - box[0], box[3] - box[1]),
            detail={"template": hit_name, "score": round(score, 3), "name": argv.node_name})


def pick_expected_block(blocks, expected: list[str], on_tie: str = TIE_BIGGEST):
    """按 expected 文案挑块：归一化后「包含」即命中，表序优先；并列按 `on_tie` 裁。

    与 `advance` 的分工：那边是「未知页面找推进按钮」，并列即弃权；这边默认「已知文案
    定位」，调用方用紧 roi 保证不串字，并列只意味着同一元素的重复检测，故取大框。差别
    只有并列策略一项，判据内核只有一份（`text_blocks.select`）——两边各写一遍时，同一屏
    两块同文案会在两条通路上点不同的块。

    `on_tie="abstain"` 供**高风险按钮**逐节点选择：紧 roi 挡不住「领取奖励 / 领取并续费」
    这种同序并列时（2026-11-30 月卡事故），按面积取大正好会点中付费那颗；弃权保住的是
    「这一步过不去、下一轮重试」，而不是把选择权交给面积。

    返回 OcrBlock 或 None；expected 空表返回 None（无依据不命中）。
    """
    block, _word, _tied = select(blocks, words=expected, on_tie=on_tie)
    return block


class OcrRecognizer(CustomRecognition):
    """OCR 定位桥：`MaaRM_Ocr` 的实现——roi 内 det 分块 + 按文案取块。

    用途：透明底/换肤背景上模板匹配脆的锚点（如大厅底栏「经营」按钮）改走文案
    定位。OCR 本来就分块且每块带位置，所以只有一条路径：条带内 det 出所有文字块、
    按 expected 选中目标块、点击其框；rec-only（整条读串）形态不进桥。

    节点参数（契约见 core/bridge_contract.py 的 MaaRM_Ocr 声明；编辑器 schema 由它生成）：
        expected   ["经营"]     命中文案（块文本归一化后包含任一即命中，表序优先）
        roi        [x0,y0,x1,y1] 归一化搜索条带。**必须收紧到目标文字**：宽条带
                   会把相邻按钮串进同一块（实测「经营」条带稍宽即读成「色经」）
        min_score  0.5          文字置信度下限
        on_tie     "biggest"    同序并列多块时的裁法：`biggest` 取大块（默认，紧 roi 下
                   并列通常只是重复检测）；`abstain` 弃权不命中，给高风险按钮用——
                   紧 roi 挡不住「领取奖励 / 领取并续费」这类并列时，取大块会点中付费那颗

    帧源与识别框语义同 MaaRM_Template（argv.image 注入帧 / MaaFW rect=(x,y,w,h)）。
    """

    def __init__(self, graph: NavGraph):
        super().__init__()
        self._graph = graph
        # 「引擎不可用」与「文案未命中」都要按边沿记录：常驻图里没命中的节点
        # 每轮都会重试，逐轮打就是稳态重复（与 TemplateRecognizer._miss_nodes 同款）。
        self._miss_edges: set[str] = set()
        # 并列策略写错字同样按边沿报：它是节点配置错误，重试也不会自愈。
        self._bad_tie: set[str] = set()

    def analyze(self, context, argv):
        p = _parse(argv.custom_recognition_param)
        name = argv.node_name
        expected = [w for w in (p.get("expected") or []) if isinstance(w, str) and w]
        if not expected:
            self._graph._log(f"[v4] 节点「{name}」MaaRM_Ocr 无 expected，"
                             "判为识别失败", "ERROR")
            return self.AnalyzeResult(box=None, detail={"error": "无识别依据"})
        on_tie = p.get("on_tie", TIE_BIGGEST)
        if on_tie not in (TIE_ABSTAIN, TIE_BIGGEST):
            if name not in self._bad_tie:
                self._bad_tie.add(name)
                self._graph._log(
                    f"[v4] 「{name}」MaaRM_Ocr 的 on_tie={on_tie!r} 非法（只认 "
                    f"{TIE_BIGGEST}/{TIE_ABSTAIN}），按弃权处理——宁可这一页过不去，"
                    f"也不猜着点", "ERROR")
            return self.AnalyzeResult(box=None, detail={"error": "on_tie 非法"})
        frame = _frame_bgr(self._graph, argv)
        if frame is None:
            return self.AnalyzeResult(box=None, detail={"error": "截图失败"})
        # 取景边界已统一为 BGR；OCR 引擎入口收 RGB（见 core/image_io 通道序）。
        # _last_frame 同步更新，动作桥（MaaRM_Click）据此换算框中心。
        import cv2
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        self._graph._last_frame = frame
        H, W = rgb.shape[:2]
        if H <= 0 or W <= 0:
            return self.AnalyzeResult(box=None, detail={"error": "帧尺寸非法"})

        zone = clamp_zone(p.get("roi") or (0.0, 0.0, 1.0, 1.0))
        blocks = get_det_engine().recognize_blocks_in(
            rgb, zone, min_score=float(p.get("min_score", DEFAULT_OCR_MIN_SCORE)))
        if blocks is None:
            if name not in self._miss_edges:
                self._miss_edges.add(name)
                self._graph._log(f"[v4] 「{name}」OCR 定位不可用（引擎未就绪），"
                                 "本次不命中", "WARNING")
            return self.AnalyzeResult(box=None, detail={"error": "ocr_unavailable"})

        hit = pick_expected_block(blocks, expected, on_tie)
        if hit is None:
            if name not in self._miss_edges:
                self._miss_edges.add(name)
                self._graph._log(f"[v4] 「{name}」OCR 定位未命中（检出 {len(blocks)} 块，"
                                 f"无「{expected[0]}」）", "DEBUG")
            return self.AnalyzeResult(box=None, detail={"blocks": len(blocks)})
        self._miss_edges.discard(name)

        x1, y1, x2, y2 = hit.rect
        self._graph._publish_nav(name, phase="hit", template=f"ocr:{hit.text}",
                                 score=1.0, box=(x1, y1, x2, y2))
        self._graph._log(f"[v4] 「{name}」OCR 定位：命中「{hit.text}」"
                         f"@({(x1 + x2) / 2:.2f},{(y1 + y2) / 2:.2f})", "DEBUG")
        return self.AnalyzeResult(
            # MaaFW rect 契约 = (x, y, w, h)
            box=(x1 * W, y1 * H, (x2 - x1) * W, (y2 - y1) * H),
            detail={"text": hit.text, "expected": expected[0], "name": name})


def color_match_block(frame_bgr, roi, lower, upper, *, method=40, connected=True):
    """HSV 区间取块（`MaaRM_ColorMatch` 的内核，纯函数可单测）。

    语义对齐框架原生 ColorMatch（maafw 5.12.3 `ColorMatcher`）：method 直传
    `cv::cvtColor`（40 = COLOR_BGR2HSV，H 0-179）；lower/upper 成对走 `inRange`；
    connected=true 按连通域取块（count = 块包围盒内前景像素数，对齐
    `count_non_zero_with_connected`），false 数 roi 全体前景（count 总数、
    box 全域包围盒，对齐 `count_non_zero`）。多区间取掩码并集（框架按区间
    各出结果再合并，对单块窗口语义等价）。

    返回 (box, count)，box 为全帧像素 (x, y, w, h)；无前景像素返回 None。
    阈值过滤（count 下限）由调用方做——与框架一致，过滤属结果挑选而非取块。
    """
    import cv2
    import numpy as np

    fh, fw = frame_bgr.shape[:2]
    rx, ry, rw, rh = roi
    x0, y0 = max(0, int(rx)), max(0, int(ry))
    x1, y1 = min(fw, int(rx + rw)), min(fh, int(ry + rh))
    if x1 - x0 <= 0 or y1 - y0 <= 0:
        return None
    color = cv2.cvtColor(frame_bgr[y0:y1, x0:x1], method)
    mask = None
    for lo, hi in zip(lower, upper, strict=True):  # 契约要求逐行成对，长度不等即配置错
        m = cv2.inRange(color, np.array(lo, dtype=np.uint8), np.array(hi, dtype=np.uint8))
        mask = m if mask is None else cv2.bitwise_or(mask, m)
    if mask is None:      # 区间为空（lower/upper 无配对）时无前景可取
        return None
    if connected:
        n, _labels, stats, _cents = cv2.connectedComponentsWithStats(mask, connectivity=8)
        best = None  # (count, x, y, w, h)：取像素数最大块，平手取最左
        for i in range(1, n):
            bx, by, bw, bh, _area = stats[i]
            count = int(cv2.countNonZero(mask[by:by + bh, bx:bx + bw]))
            if best is None or (count, -bx) > (best[0], -best[1]):
                best = (count, bx, by, bw, bh)
        if best is None:
            return None
        count, bx, by, bw, bh = best
        return ((x0 + bx, y0 + by, bw, bh), count)
    count = int(cv2.countNonZero(mask))
    if count == 0:
        return None
    bx, by, bw, bh = cv2.boundingRect(mask)
    return ((x0 + bx, y0 + by, bw, bh), count)


class ColorMatchRecognizer(CustomRecognition):
    """颜色取块桥：`MaaRM_ColorMatch` 的实现——HSV 区间内按连通/总数取块。

    为什么不是原生 ColorMatch：仓库几何统一「归一化角形式」（truth 对一切
    rect/roi 键强制 [0,1] 且 x1<x2），而原生识别器的 roi 是像素 (x,y,w,h) 形，
    进不了真源。本桥把归一化 rect 转像素后走同一套 inRange/连通域语义
    （见 `color_match_block`）。

    节点参数（契约见 core/bridge_contract.py 的 MaaRM_ColorMatch 声明；编辑器 schema 由它生成）：
        rect       [x0,y0,x1,y1] 归一化搜索区（收紧到目标色块）
        lower      [[h,s,v], ...] HSV 下限（多区间成对）
        upper      [[h,s,v], ...] HSV 上限
        method     40 = COLOR_BGR2HSV（缺省）
        connected  true = 取像素数最大的连通块（缺省 true）
        count      命中下限：块（或总数）像素数 ≥ count 才算命中（缺省 1）

    帧源同 MaaRM_Template；命中框 = 取块包围盒（MaaFW rect 契约），点击即框中心。
    """

    def __init__(self, graph: NavGraph):
        super().__init__()
        self._graph = graph
        # 未命中按边沿记录，同 OcrRecognizer：常驻图 miss 节点逐轮重试，不逐轮刷。
        self._miss_edges: set[str] = set()

    def analyze(self, context, argv):
        p = _parse(argv.custom_recognition_param)
        lower = [r for r in (p.get("lower") or []) if isinstance(r, list)]
        upper = [r for r in (p.get("upper") or []) if isinstance(r, list)]
        if (not lower or len(lower) != len(upper)
                or any(len(r) < 3 for r in lower + upper)):
            self._graph._log(f"[v4] 节点「{argv.node_name}」MaaRM_ColorMatch 缺 "
                             "lower/upper 或区间不成对，判为识别失败", "ERROR")
            return self.AnalyzeResult(box=None, detail={"error": "无识别依据"})
        # color_match_block 的缺省 method 是 BGR2HSV，取值域是 BGR：走同一个取景边界。
        frame = _frame_bgr(self._graph, argv)
        if frame is None:
            return self.AnalyzeResult(box=None, detail={"error": "截图失败"})
        self._graph._last_frame = frame
        H, W = frame.shape[:2]
        x1, y1, x2, y2 = p.get("rect") or (0.0, 0.0, 1.0, 1.0)
        roi_px = (int(x1 * W), int(y1 * H), int((x2 - x1) * W), int((y2 - y1) * H))
        res = color_match_block(
            frame, roi_px, lower, upper,
            method=int(p.get("method", DEFAULT_COLORMATCH_METHOD)),
            connected=bool(p.get("connected", DEFAULT_COLORMATCH_CONNECTED)))
        threshold = int(p.get("count", 1))
        name = argv.node_name
        if res is None or res[1] < threshold:
            got = 0 if res is None else res[1]
            if name not in self._miss_edges:
                self._miss_edges.add(name)
                self._graph._log(f"[v4] 「{name}」颜色取块未命中"
                                 f"（ROI 内前景 {got}px < 阈 {threshold}）", "DEBUG")
            return self.AnalyzeResult(box=None, detail={"count": got})
        self._miss_edges.discard(name)
        box, count = res
        self._graph._publish_nav(name, phase="hit", template="color",
                                 score=1.0,
                                 box=(box[0] / W, box[1] / H,
                                      (box[0] + box[2]) / W, (box[1] + box[3]) / H))
        self._graph._log(f"[v4] 「{name}」颜色取块：{count}px @({box[0]},{box[1]},"
                         f"{box[2]}x{box[3]})", "DEBUG")
        return self.AnalyzeResult(box=box, detail={"count": count})


class ProbeAction(CustomAction):
    """只读识别桥：`MaaRM_Probe` 的实现。

    与 `MaaRM_Click` 的关键差别——它**不点、不导航、不开调试段、不持手柄租约**，
    只做「取一帧 → 用框架原生 `Context.run_recognition(节点, 该帧)` → 按 id 回传」。

    节点参数（由 `NavGraph.probe` 经 pipeline_override 注入）：
        probe_id    本次调用的唯一标识（结果按它索引，迟到回写据此丢弃）
        node        要识别的真源节点名
    """

    def __init__(self, graph: NavGraph):
        super().__init__()
        self._graph = graph

    def run(self, context, argv):
        p = _parse(argv.custom_action_param)
        pid = str(p.get("probe_id") or "")
        node = str(p.get("node") or "")
        if not pid or not node:
            # 参数缺失不抛异常：框架会把桥异常吞成 succeeded=True（A0 实测），
            # 抛出去也换不来一次失败状态，只会污染日志。
            self._graph._log("[只读识别] 桥参数缺失（probe_id/node），本次按无结果", "WARNING")
            return True
        if context is None:
            self._graph._commit_probe(pid, outcome=ProbeOutcome.NOT_READY,
                                      error="context 缺失")
            return True
        try:
            # CustomAction.RunArg 无 image 字段（不同于识别桥的 argv.image），
            # 须由桥调 probe_frame() 从中心缓存自取一帧。
            frame = self._graph.probe_frame()
            if frame is None:
                self._graph._commit_probe(pid, outcome=ProbeOutcome.NOT_READY,
                                          error="截图失败")
                return True
            detail = context.run_recognition(node, frame)
            if detail is None:
                # 框架没有返回识别详情：这次没有取得「页面在不在」的证据，
                # 不能把 None 压成 hit=False 交给上层当未命中。
                self._graph._commit_probe(pid, outcome=ProbeOutcome.NOT_READY,
                                          error="无识别详情")
                return True
            hit = bool(getattr(detail, "hit", False))
            if hit:
                # 识别回调抛异常时，MaaFW 5.12.3 仍返回 hit=True 与零面积框。
                # 零框不是页面证据：必须归入本次未取得结果，不能报 HIT。
                box = _extract_reco_box(getattr(detail, "box", None))
                if box is not None and (box[2] <= 0 or box[3] <= 0):
                    self._graph._commit_probe(
                        pid, outcome=ProbeOutcome.NOT_READY,
                        error="识别框为空（识别链异常）")
                    return True
            if not hit:
                err = _recognizer_error(detail)
                if err:
                    # 识别器自己报了数据错误（截图失败 / 无识别依据 / 模板不可读）：
                    # 框架跑完了一次识别，但没有产生可用的负证据。
                    self._graph._commit_probe(pid, outcome=ProbeOutcome.NOT_READY,
                                              error=err)
                    return True
            self._graph._commit_probe(
                pid, outcome=ProbeOutcome.HIT if hit else ProbeOutcome.MISS)
        except Exception as exc:  # noqa: BLE001 —— 桥异常只能自己记账，框架不传播
            self._graph._commit_probe(pid, outcome=ProbeOutcome.NOT_READY,
                                      error=f"{type(exc).__name__}: {exc}")
        return True


def _resolve_frame_size(graph) -> tuple[int, int] | None:
    """取有效帧尺寸 (W, H)；未缓存时补取一帧，不可用或非二元组返回 None。"""
    size = graph.frame_size()
    if not (isinstance(size, tuple) and len(size) == 2):
        return None
    w, h = size
    if not (isinstance(w, (int, float)) and isinstance(h, (int, float))):
        return None
    if w <= 0 or h <= 0:
        # v4 识别走 argv.image（注入帧），从不触 graph.frame()，_last_frame
        # 无更新方——这里补取一帧只为尺寸（WGC 缓存同源同尺寸，归一化不偏移）。
        graph.frame()
        size = graph.frame_size()
        if not (isinstance(size, tuple) and len(size) == 2):
            return None
        w, h = size
    if not (isinstance(w, (int, float)) and isinstance(h, (int, float))) or w <= 0 or h <= 0:
        return None
    return int(w), int(h)


def _dispatch_click(
    graph,
    node_name: str,
    cx: float,
    cy: float,
    box_norm: tuple[float, float] | None,
    *,
    timeout_s: float,
    frame_size: tuple[int, int] | None,
) -> bool:
    """统一发布点击意图、派发 Clicker 并归类失败原因（ClickAction 与 InputAction 共用）。"""
    if frame_size is not None:
        w, h = frame_size
        graph._publish_intent(node_name, cx * w, cy * h, "pending")
    graph.last_click_sent = True
    ok = graph.click(cx, cy, box_norm, timeout_s=timeout_s)
    if frame_size is not None:
        w, h = frame_size
        graph._publish_intent(node_name, cx * w, cy * h, "ok" if ok else "failed")
    if not ok:
        reason = graph.last_click_error
        if reason == "gamepad_unbound":
            # 模式是 gamepad 却拿不到绑定：点击通路整体不可用，重试没有意义。
            graph.report_fatal("手柄未绑定而点击方式为 gamepad")
        # 模板逐字保留（日志归属机检锁定了这句），原因单独一行便于定位。
        graph._log(f"[跳转图] 节点「{node_name}」点击未到位", "WARNING")
        if reason:
            graph._log(f"[跳转图] 节点「{node_name}」点击失败原因: {reason}", "DEBUG")
    return ok


def _dispatch_drag(
    graph,
    node_name: str,
    fx: float,
    fy: float,
    tx: float,
    ty: float,
    duration_ms: int,
    *,
    frame_size: tuple[int, int] | None,
) -> bool:
    """统一发布拖拽意图、派发 Clicker 并归类失败原因（InputAction 的 drag 通路）。"""
    if frame_size is not None:
        w, h = frame_size
        graph._publish_intent(node_name, fx * w, fy * h, "pending")
    graph.last_click_sent = True
    ok = graph.drag(fx, fy, tx, ty, duration_ms)
    if frame_size is not None:
        w, h = frame_size
        graph._publish_intent(node_name, tx * w, ty * h, "ok" if ok else "failed")
    if not ok:
        reason = graph.last_click_error
        graph._log(f"[跳转图] 节点「{node_name}」拖动未到位", "WARNING")
        if reason:
            graph._log(f"[跳转图] 节点「{node_name}」拖动失败原因: {reason}", "DEBUG")
    return ok


def _extract_reco_box(raw_box) -> tuple[float, float, float, float] | None:
    """从 MaaFW Rect / 4 元序列解出 (x, y, w, h)；测试未桩 box 时返回 None。"""
    try:
        rx, ry, rw, rh = raw_box
    except (TypeError, ValueError):
        return None
    vals = (rx, ry, rw, rh)
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
        return None
    return vals


def _check_reco_box(
    graph, argv, *, allow_inverse: bool = False, action_word: str = "点击",
) -> tuple[bool, tuple[float, float, float, float] | None]:
    """校验识别命中框非空；回调异常时 MaaFW 会带着零面积框 (0,0,0,0) 进动作。

    allow_inverse=True 时允许故意反相命中（`reco_detail.hit is False` 且零框），
    其余情况遇到零面积框一律拒绝点击并记 ERROR，避免盲点。
    """
    box = _extract_reco_box(getattr(argv, "box", None))
    if box is None:
        return True, None
    rx, ry, rw, rh = box
    if rw <= 0 or rh <= 0:
        if allow_inverse and getattr(getattr(argv, "reco_detail", None), "hit", None) is False:
            return True, box
        # 零面积框不是合法识别结果（匹配引擎保证 w/h ≥4），只可能是识别链
        # 断裂（如回调异常时框架仍走动作、rect 保持初值）。此时点击会盲落
        # 错位或无依据的屏幕位置——拒绝执行，节点走 on_error，故障留在日志里。
        graph._log(
            f"[v4] 「{argv.node_name}」识别框为空 (rect=({rx},{ry},{rw},{rh}))，"
            f"拒绝{action_word}——请排查识别链路", "ERROR")
        return False, None
    return True, box


class ClickAction(CustomAction):
    """动作桥：识别框中心 → Clicker 点击（前台鼠标 / 后台手柄导航+A / 意图）。

    节点参数：
        wait_after_ms    800    点击后的停顿**上限**（页面动画）
        settle           —      可选。给了就改为条件等待：按 CLICK_SETTLE_POLL_S
                                轮询当前帧，源按钮在它的 ROI 里认不出来（分数低于
                                threshold）即认定画面已切走、立即收工；任何情况下
                                都不超过 wait_after_ms。规格与节点 recognition 同源
                                （真源生成器复制同一份 rect/templates/threshold/
                                colorspace），判据只答「当前页是否已离开」——落地页
                                到没到位仍由模块侧确认探针 + 步级重试窗口裁决。
                                不给 settle = 旧的固定 sleep（startup / 归档真源照旧）。
        timeout_s        20.0   手柄导航到位的等待上限（超时算失败，走 on_error）

    落点恒为识别命中框中心；要按固定点落点用 MaaRM_Input 的 point（节点级 target 也行），
    不要往本参数里造键。历上有过 gamepad_button / duration 两个键，实现从不读取，已删。
    """

    def __init__(self, graph: NavGraph):
        super().__init__()
        self._graph = graph

    def run(self, context, argv):
        p = _parse(argv.custom_action_param)
        ok_box, box = _check_reco_box(self._graph, argv)
        if not ok_box or box is None:
            return False
        rx, ry, rw, rh = box  # MaaFW rect 契约 (x, y, w, h)
        size = _resolve_frame_size(self._graph)
        if size is None:
            # 拿不到帧尺寸 = 截图链路已经不工作了，不是「这一帧没认出来」。
            self._graph.report_fatal("取不到截图帧尺寸，采集链路中断")
            return False
        W, H = size
        cx, cy = (rx + rw / 2) / W, (ry + rh / 2) / H
        box_norm = (rw / W, rh / H)
        self._graph._log(f"[v4] 「{argv.node_name}」点击 rect=({rx},{ry},{rw},{rh}) "
                         f"帧 {W}x{H} 归一化=({cx:.3f},{cy:.3f})", "DEBUG")
        ok = _dispatch_click(
            self._graph, argv.node_name, cx, cy, box_norm,
            timeout_s=float(p.get("timeout_s", 20.0)),
            frame_size=size,
        )
        self._graph.last_click_landed = self._wait_after_click(p, argv.node_name)
        return ok

    def _wait_after_click(self, p: dict, node_name: str) -> bool | None:
        """点击后停顿：有 settle 规格则「画面切走即返回」，否则固定 sleep。

        2026-11-06 实机（会话 20261106_185832，nav 帧 894→895）：确认上阵按钮
        ROI 分数 0.814→0.250 与驾驶页齿轮 0.882 出现在同一帧，识别零滞后；旧的
        固定 800ms 让动作节点在画面已切走后仍挂着，节点标注比画面晚 0.75~0.85s。
        这里只把「固定睡」换成**有上限**的条件等待，不改步级重试的窗口、轮询与
        重发上限；条件不满足（点了没反应、按钮还在）时行为与旧版完全一致。
        为何不用节点级 `inverse` 探针表达「按钮已消失」：需要另建探针节点、由 Python
        再驱动一次跑图，且受节点 `rate_limit` 节流，不如动作内部轻量轮询贴合需求。

        返回值 = 「源按钮是否已消失」这一点击生效信号，供步级机当 verdict：
        True=按钮消失（点击生效）；False=兜底时限内按钮仍在（点击被吞）；
        None=无 settle / 异常 / 停止，判不了，调用方回退落地页确认。
        """
        graph = self._graph
        budget_s = max(0.0, float(p.get("wait_after_ms", 800)) / 1000.0)
        settle = p.get("settle")
        if budget_s <= 0 or not isinstance(settle, dict) or not settle.get("templates"):
            graph.ctx.lifecycle.sleep(budget_s)
            return None

        names = [strip_ext(n) for n in settle["templates"] if isinstance(n, str) and n]
        # 模板缺失会让「认不出来」恒真 → 等于静默删掉 800ms 兜底。先证实模板都在，
        # 缺一个就退回旧的固定睡，并把故障留在日志里。
        try:
            tpls = [load_template(n, graph.image_dirs) for n in names]
        except Exception as exc:  # noqa: BLE001 —— 模板目录异常同样不得改写点击结果
            graph._log(f"[v4] 「{node_name}」settle 模板加载异常（{exc!r}），退回固定停顿",
                       "WARNING")
            tpls = []
        if not tpls or any(t is None for t in tpls):
            graph._log(f"[v4] 「{node_name}」settle 模板不可用，退回固定停顿", "WARNING")
            graph.ctx.lifecycle.sleep(budget_s)
            return None

        rect = settle.get("rect") or (0, 0, 1, 1)
        threshold = float(settle.get("threshold", DEFAULT_SETTLE_THRESHOLD))
        colorspace = settle.get("colorspace", "rgb")
        deadline = time.monotonic() + budget_s
        started = time.monotonic()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                graph._log(f"[v4] 「{node_name}」点击后 {budget_s * 1000:.0f}ms 内"
                           "按钮仍在，按兜底收工", "DEBUG")
                return False
            try:
                frame = graph.frame()
            except Exception:  # noqa: BLE001 —— 取帧异常按「这一轮没帧」处理
                frame = None
            if frame is not None:
                try:
                    H, W = frame.shape[:2]
                    x1, y1, x2, y2 = rect
                    roi = (int(x1 * W), int(y1 * H),
                           int((x2 - x1) * W), int((y2 - y1) * H))
                    # 与识别同一内核与同一判定：多模板取最高分、逐模板阈值可用。
                    # 此前这里是第三套选择规则（单阈值、先命中即 break）。
                    box, best, _hit = find_any_cs(
                        frame, names, graph.image_dirs, colorspace=colorspace,
                        threshold=threshold, roi=roi)
                    visible = box is not None
                except Exception as exc:  # noqa: BLE001 —— 匹配异常不得改写点击结果
                    graph._log(f"[v4] 「{node_name}」settle 匹配异常（{exc!r}），"
                               "退回固定停顿", "WARNING")
                    graph.ctx.lifecycle.sleep(max(0.0, deadline - time.monotonic()))
                    return None
                if not visible:
                    graph._log(f"[v4] 「{node_name}」点击后 "
                               f"{(time.monotonic() - started) * 1000:.0f}ms 按钮已不可见"
                               f"（ROI 最高分 {best:.3f} < {threshold:.3f}），提前收工",
                               "DEBUG")
                    return True
            if not graph.ctx.lifecycle.sleep(min(CLICK_SETTLE_POLL_S, remaining)):
                return None  # 停止信号：不再等，也不影响已发出的点击结果


# 真源里可写的按钮名 → vgamepad 按钮位（一手核对：vgamepad/win/vigem_commons.py）。
# 扳机 LT/RT 故意不在表里：它们是模拟量（left_trigger(value)），没有"按下-松开"
# 语义，写进按键表只会得到一个常量而游戏毫无反应。
GAMEPAD_BUTTONS = {
    "A": "XUSB_GAMEPAD_A", "B": "XUSB_GAMEPAD_B",
    "X": "XUSB_GAMEPAD_X", "Y": "XUSB_GAMEPAD_Y",
    "LB": "XUSB_GAMEPAD_LEFT_SHOULDER", "RB": "XUSB_GAMEPAD_RIGHT_SHOULDER",
    "START": "XUSB_GAMEPAD_START", "BACK": "XUSB_GAMEPAD_BACK",
    "LS": "XUSB_GAMEPAD_LEFT_THUMB", "RS": "XUSB_GAMEPAD_RIGHT_THUMB",
    "UP": "XUSB_GAMEPAD_DPAD_UP", "DOWN": "XUSB_GAMEPAD_DPAD_DOWN",
    "LEFT": "XUSB_GAMEPAD_DPAD_LEFT", "RIGHT": "XUSB_GAMEPAD_DPAD_RIGHT",
}


class InputAction(CustomAction):
    """输入原语动作：固定坐标点击、手柄按键、两点拖拽——MaaRM_Click 覆盖不到的三种场合。

    为什么必须自建而不用框架内置 action：v4 的 Tasker 绑的是 WgcapController，
    它的 click/click_key/key_down/… 全部 `return True` 占位（宪法 6：帧只从中心
    缓存来，输入也不经框架通道）。内置动作在这里会**假成功**——日志干净、屏幕上
    什么都不发生。真实输入只有这一条通路，与 MaaRM_Click 同一个出口。

    节点参数（point / button / drag 三选一，多给或都不给都算配置错误）：
        point         [cx, cy]  归一化 0..1（与真源一切几何同族），走 graph.click
        button        "B"       GAMEPAD_BUTTONS 表里的名字
        drag          {from:[x, y], to:[x, y], duration_ms}
                                两点拖拽，坐标同口径；用于滑块、长按拖动这类动作
        timeout_s     20.0      point：手柄导航到位的等待上限
        duration      0.15      button：按住时长（秒）
        wait_after_ms 800       输入后的停顿（页面动画），三种模式共用
    """

    def __init__(self, graph: NavGraph):
        super().__init__()
        self._graph = graph

    def run(self, context, argv):
        p = _parse(argv.custom_action_param)
        point, button, drag = p.get("point"), p.get("button"), p.get("drag")
        if sum(v is not None for v in (point, button, drag)) != 1:
            self._graph._log(f"[v4] 「{argv.node_name}」MaaRM_Input 参数非法：point、"
                             f"button、drag 必须且只能给一个（收到 {p!r}）", "ERROR")
            return False
        if point is not None:
            return self._run_point(argv, point, p)
        if button is not None:
            return self._run_button(argv, button, p)
        return self._run_drag(argv, drag, p)

    def _sleep_after(self, p: dict) -> None:
        self._graph.ctx.lifecycle.sleep(float(p.get("wait_after_ms", 800)) / 1000.0)

    def _run_point(self, argv, point, p) -> bool:
        try:
            cx, cy = float(point[0]), float(point[1])
        except (TypeError, ValueError, IndexError):
            self._graph._log(f"[v4] 「{argv.node_name}」point 须为 [x, y] 两个归一化数，"
                             f"收到 {point!r}", "ERROR")
            return False
        if not (0.0 <= cx <= 1.0 and 0.0 <= cy <= 1.0):
            self._graph._log(f"[v4] 「{argv.node_name}」point 越界 {point!r}（口径 0..1）",
                             "ERROR")
            return False
        ok_box, _box = _check_reco_box(self._graph, argv, allow_inverse=True)
        if not ok_box:
            return False
        self._graph._log(f"[v4] 「{argv.node_name}」固定坐标点击 ({cx:.3f},{cy:.3f})", "DEBUG")
        ok = _dispatch_click(
            self._graph, argv.node_name, cx, cy, None,
            timeout_s=float(p.get("timeout_s", 20.0)),
            frame_size=_resolve_frame_size(self._graph),
        )
        self._sleep_after(p)
        return ok

    def _run_button(self, argv, button, p) -> bool:
        key = button.upper() if isinstance(button, str) else ""
        attr = GAMEPAD_BUTTONS.get(key)
        if attr is None:
            self._graph._log(f"[v4] 「{argv.node_name}」button={button!r} 不在按钮表里"
                             f"（可选 {'/'.join(GAMEPAD_BUTTONS)}；LT/RT 是模拟扳机，不按键）",
                             "ERROR")
            return False
        from maaracing_master.core.vgamepad_lazy import vg
        try:
            btn = getattr(vg.XUSB_BUTTON, attr)   # 懒代理：无驱动机器在这里抛
        except Exception as exc:  # noqa: BLE001 —— 驱动缺失必须是可诊断的失败
            self._graph._log(f"[v4] 「{argv.node_name}」按 {key} 放弃：虚拟手柄不可用"
                             f"（{exc}）→ 需安装 ViGEmBus 驱动", "ERROR")
            return False
        ok = self._graph.press_gamepad_button(btn, duration=float(p.get("duration", 0.15)))
        if not ok:
            self._graph._log(f"[v4] 「{argv.node_name}」按 {key} 未执行（手柄未绑定或仅 "
                             "gamepad 模式可用）", "WARNING")
        self._sleep_after(p)
        return ok

    def _run_drag(self, argv, drag, p) -> bool:
        if not isinstance(drag, dict):
            self._graph._log(f"[v4] 「{argv.node_name}」drag 须为对象 "
                             f"{{from:[x,y], to:[x,y], duration_ms:int}}，收到 {drag!r}", "ERROR")
            return False
        try:
            fx, fy = float(drag["from"][0]), float(drag["from"][1])
            tx, ty = float(drag["to"][0]), float(drag["to"][1])
        except (KeyError, TypeError, ValueError, IndexError):
            self._graph._log(f"[v4] 「{argv.node_name}」drag.from / drag.to 须为两个归一化数，"
                             f"收到 {drag!r}", "ERROR")
            return False
        if not all(0.0 <= v <= 1.0 for v in (fx, fy, tx, ty)):
            self._graph._log(f"[v4] 「{argv.node_name}」drag 坐标越界 {drag!r}（口径 0..1）",
                             "ERROR")
            return False
        duration_ms = float(drag.get("duration_ms", 500))
        duration_ms = min(3000.0, max(50.0, duration_ms))
        ok_box, _box = _check_reco_box(self._graph, argv, action_word="拖动")
        if not ok_box:
            return False
        self._graph._log(f"[v4] 「{argv.node_name}」拖拽 ({fx:.3f},{fy:.3f})→"
                         f"({tx:.3f},{ty:.3f}) {duration_ms:.0f}ms", "DEBUG")
        ok = _dispatch_drag(
            self._graph, argv.node_name, fx, fy, tx, ty, int(duration_ms),
            frame_size=_resolve_frame_size(self._graph),
        )
        self._sleep_after(p)
        return ok


DEFAULT_PIPELINE_FILENAME = "default_pipeline.json"


def _load_shared_defaults(dirs: list[Path]) -> dict:
    """收集真源目录里的共享默认值文件（MaaFW 原生 ``default_pipeline.json`` 格式）。

    最多允许一份（多处同时出现 = 双真源，直接报错）；返回其顶层 ``Default`` 键的
    字段表（无文件或无该键返回空 dict）。**实测 maafw 5.12.3 没有原生套用机制**
    ——``Default`` 顶层键会被当普通节点注册（2026-11-21 实证），故由
    ``_post_pipeline_merged`` 在 post 前以 Python 侧套用同一份文件；框架升级带上
    ``DefaultPipelineMgr`` 后可删掉套用逻辑，文件格式不用动。
    """
    doc: dict | None = None
    owner: Path | None = None
    for d in dirs:
        f = d / DEFAULT_PIPELINE_FILENAME
        if not f.is_file():
            continue
        if doc is not None:
            raise ValueError(
                f"default_pipeline.json 双真源: {owner} 与 {f}（共享默认值只允许一份）")
        doc = json.loads(f.read_text(encoding="utf-8-sig"))
        owner = f
    if not isinstance(doc, dict):
        return {}
    fields = doc.get("Default")
    return fields if isinstance(fields, dict) else {}


def _fill_pipeline_defaults(root: Path, fields: dict) -> tuple[int, list[str]]:
    """对目录内每个节点 JSON 缺省的 timing 字段补共享默认值。

    返回 ``(被补齐的节点数, 解析失败被跳过的文件名)``——告警由调用方（持有
    「有组走组」包装器）统一发，本函数不做日志直调。

    协议缺省四件套（pre/post_delay 各 200ms、rate_limit 1000ms、timeout 20s）对
    UI 导航全是陷阱：不写字段 = 每次执行白等 400ms、识别轮询被拖到秒级、未命中
    一等 20 秒。各模块手写节点向来显式写齐，本兜底只接住未来漏写的节点——显式
    值一律不覆盖。``$`` 前缀根键（MPE 元数据）与非对象条目跳过；解析失败的文件
    不静默（套用不完整必须可发现）。
    """
    filled = 0
    skipped: list[str] = []
    for path in sorted(root.rglob("*.json")):
        if path.name == DEFAULT_PIPELINE_FILENAME:
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            skipped.append(f"{path.name}（{exc!r}）")
            continue
        file_filled = 0
        for name, node in doc.items():
            if name.startswith("$") or not isinstance(node, dict):
                continue
            added = False
            for key, val in fields.items():
                if key not in node:
                    node[key] = val
                    added = True
            if added:
                file_filled += 1
        if file_filled:
            filled += file_filled
            path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return filled, skipped


def _post_pipeline_merged(resource: Resource, dirs: list[Path], tag: str,
                          group_id: str | None = None) -> bool:
    """支持互指文件集的 post_pipeline：多条目（目录或单文件）合并临时目录后一次 post。

    MaaFW 在 post 时即校验 next/on_error 引用闭合（C++ PipelineChecker）——
    互指条目（global 骨架 ↔ 模块图）分次 post 时先加载者必失败。框架在
    post 时同步解析为内部节点，加载完成即清理临时目录，源文件/目录（MPE
    编辑入口）不受影响。仅一个目录条目时直接 post，无合并开销。
    group_id 非空时过程日志归入该组（调用方显式捕获的组号）。

    共享默认值：目录集里带 ``default_pipeline.json`` 时，合并后、post 前把其
    ``Default`` 字段套到缺省节点上（maafw 5.12.3 无原生机制，见
    ``_load_shared_defaults``）——此时即使单目录也走合并路径，避免把 ``Default``
    键当节点 post 出去。
    """
    def _lg(msg: str, level: str = "ERROR") -> None:
        if group_id is not None:
            logger.log(msg, level, group_id=group_id, fields={"layer": "detail"})
        else:
            logger.log(msg, level)

    for d in dirs:
        if not d.exists():
            _lg(f"[{tag}] 真源路径不存在: {d}")
            return False
    default_fields = _load_shared_defaults(dirs)
    use_merge = not (len(dirs) == 1 and dirs[0].is_dir() and not default_fields)
    merged_dir: Path | None = None
    if use_merge:
        merged_tmp = Path(tempfile.mkdtemp(prefix="pipeline-graph-"))
        try:
            seen: dict[str, Path] = {}
            for d in dirs:
                files = [d] if d.is_file() else list(d.rglob("*.json*"))
                base = d.parent if d.is_file() else d
                for f in files:
                    rel = f.relative_to(base).as_posix()
                    if rel == DEFAULT_PIPELINE_FILENAME:
                        continue  # 默认值文件不进 post（原生 5.12.3 会把它当节点）
                    if rel in seen:
                        _lg(
                            f"[{tag}] 真源文件冲突: {rel}（{seen[rel]} 与 {base}）")
                        shutil.rmtree(merged_tmp, ignore_errors=True)
                        return False
                    seen[rel] = base
                    dest = merged_tmp / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, dest)
            if default_fields:
                filled, skipped = _fill_pipeline_defaults(merged_tmp, default_fields)
                if skipped:
                    _lg(f"[{tag}] 共享默认值跳过不可解析真源: {'; '.join(skipped)}",
                        "WARNING")
                if filled:
                    _lg(f"[{tag}] 已为 {filled} 个节点套用共享默认值"
                        f"（{DEFAULT_PIPELINE_FILENAME}）", "DEBUG")
            target = merged_tmp
        except BaseException:
            shutil.rmtree(merged_tmp, ignore_errors=True)
            raise
        merged_dir = merged_tmp
    else:
        target = dirs[0]
    try:
        job = resource.post_pipeline(str(target)).wait()
    finally:
        if merged_dir is not None:
            shutil.rmtree(merged_dir, ignore_errors=True)
    if job.failed:
        _lg(f"[{tag}] pipeline 加载失败: {[str(d) for d in dirs]}")
        return False
    return True


class NavGraph:
    """一个模块的跳转图实例：装资源、注册桥、跑一段图并返回成败。

    用法（模块内）：
        self.graph = NavGraph(self.ctx)
        self.graph.add_plugin(RES_DIR / "pipeline", RES_DIR / "image")
        self.graph.run("<模块名>_从大厅进入", reached="已到达<模块>页")  # 公共段
        self.graph.run("<模块名>_开始挑战", reached="已到达<下一目标页>")    # 模块段
    """

    CLICK_POLL_S = 0.05   # 点击结果轮询间隔
    CLICK_TIMEOUT_S = 20.0  # 拖动结果等待上限（submit 同步完成，仅防卡死）
    FOREGROUND_WARN_S = 5.0  # 前台校验告警节流（dwell 重试 600ms 一次，防空降）

    def __init__(self, ctx):
        self.ctx = ctx
        self._last_fg_warn = 0.0
        self._last_drag_mode_warn = 0.0
        self.image_dirs = [CORE_RES_DIR / "image"]
        # core 侧跨模块内容按存在性纳入：共享默认值文件（default_pipeline.json）
        # 常驻；共用链节点目录尚无内容，目录不存在或无 json 时不该让 load() 对着
        # 空路径去 post_pipeline（空目录属合法状态）。
        core_pipeline = CORE_RES_DIR / "pipeline"
        self._pipeline_dirs = ([core_pipeline]
                               if core_pipeline.is_dir() and any(core_pipeline.rglob("*.json*"))
                               else [])
        self._resource = Resource()
        self._tasker = Tasker()
        self._resource.register_custom_recognition(
            RECOGNIZER_NAME, TemplateRecognizer(self, cursor_pos_provider=self.cursor_pos))
        self._resource.register_custom_recognition(
            OCR_RECOGNIZER_NAME, OcrRecognizer(self))
        self._resource.register_custom_recognition(
            COLOR_RECOGNIZER_NAME, ColorMatchRecognizer(self))
        self._resource.register_custom_recognition(
            ADVANCE_NAME, AdvanceRecognizer(self))
        self._resource.register_custom_action(ACTION_NAME, ClickAction(self))
        self._resource.register_custom_action(INPUT_ACTION_NAME, InputAction(self))
        self._resource.register_custom_action(PROBE_ACTION_NAME, ProbeAction(self))
        self._clicker: Clicker | None = None
        self._job = None          # 当前在跑的图任务句柄（stop/shutdown 要等它收摊）
        # 只读识别（probe）的结果容器：按 probe_id 索引，锁只保护状态转换与结果写入，
        # 不覆盖 post_task / 等待 / 停止。**调用串行是调用方契约**，这里不加串行锁。
        self._probe_records: dict[str, _ProbeRecord] = {}
        self._probe_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        # 最近一次停止请求覆盖到的任务句柄（按任务代次去重）：post_stop 只覆盖
        # 投递时在跑的任务，同一任务重复投递只会白等满一个超时；停止之后又投出的
        # 新任务是新的代次，需要自己的停止请求。
        self._stop_covered_job = None
        self._loaded = False
        self._last_frame = None   # 最近一次识别帧（只为动作桥换算框中心提供尺寸）
        # 本图当前挂靠的业务组号：由插件在开组/收组时同步（派发时刻快照），
        # 组边界由业务层声明，core 不自己开组；None = 无组可挂，日志按跨切面散行。
        self._log_gid: str | None = None
        # 基础设施故障通道：动作桥判定为「不是视觉没命中、而是执行环境坏了」时
        # 记在这里，轮询循环与收尾各查一次。MaaFW 的 on_error 会把动作失败与
        # 识别未命中混在一起（协议 3.1：动作失败 → on_error），所以故障不能靠
        # on_error 传播，必须有一条越过图结构的旁路。
        self._fatal: str | None = None
        self._fatal_lock = threading.Lock()
        self._outcome: str | None = None  # 上次 run 的结局（见 run 的 docstring）
        self._last_click_error: str = ""  # 上一次 click 的失败原因（供动作桥分类）
        # 上一次点击的「源按钮是否消失」settle 信号：True=生效 / False=被吞 / None=判不了。
        # 步级机（module._run_step）优先用它当 verdict，见 ClickAction._wait_after_click。
        self.last_click_landed: bool | None = None
        # 本次跑图里动作节点是否真的执行了点击：识别未命中时动作桥根本不进，不会置位。
        # 配合 last_click_landed 区分「点了但按钮没在预算内消失」与「按钮已不在、根本没点」。
        self.last_click_sent: bool = False
        self._last_static_warn = 0.0  # 画面静止告警节流（不是故障）
        # 无进展判据的心跳（只在 run 传了 stall_s 时参与判定）：WGC 只在画面变化时
        # 出帧，所以「帧号变了」是画面在动的证据；节点命中是「认出了东西」的证据。
        # 二者任一前进都算有进展——装载慢不判死，画面冻住且认不出才判死。
        self._last_frame_id = 0
        self._last_frame_at = 0.0
        self._last_hit_at = 0.0
        # 命中声明节点时按宿主给出的总时限放宽本轮 deadline（见 run 的 extend_deadlines）
        self._extend_deadlines: dict[str, float] = {}
        self._hit_extend_deadline_s: float | None = None
        self._hit_extend_node: str | None = None
        self._last_extended_deadline_s: float | None = None
        # 调试流：导航段的状态快照（节点/模板/分数/框/意图），由 core 自己的
        # 执行器提供给调试流；模块不需要为导航绘制写任何代码。
        self._nav_state: dict = {}
        self._nav_lock = threading.Lock()
        self._dbg_seg = None  # 当前导航段句柄（publish 时同步阶段标注）

    def set_log_group(self, group_id: str | None) -> None:
        """同步本图日志挂靠的业务组号（插件在组开/关时调用，不跨线程读隐式当前组）。"""
        self._log_gid = group_id

    def _log(self, msg: str, level: str = "INFO", *, diagnostic: str | None = None) -> None:
        group_id = self._log_gid
        fields = {"layer": "detail"}
        if diagnostic is not None:
            fields["diagnostic"] = diagnostic
        if group_id is not None:
            logger.log(msg, level, group_id=group_id, fields=fields)
        else:
            logger.log(msg, level, fields=fields if diagnostic is not None else None)

    @property
    def last_outcome(self) -> str | None:
        """上次 run 的结局：reached / stopped / deadline / stalled / task_failed /
        load_failed，或调用方在 `run(terminals=...)` 里声明的终点标签。

        `stalled` 只有显式启用无进展判据时才会出现（见 run）。`skipped` 不在这里
        ——它是步骤层的业务判定，导航图根本没参与。
        """
        return self._outcome

    @property
    def last_extended_deadline_s(self) -> float | None:
        """上次 run 若因 `extend_deadlines` 放宽过总时限，返回放宽后的总秒数（自该次
        run 起算）；未放宽则为 None。"""
        return self._last_extended_deadline_s

    @property
    def last_click_error(self) -> str:
        """上一次 click 的失败原因：gamepad_unbound / not_foreground / submit /
        timeout / stopped / bad_button / button_failed；空串表示成功。"""
        return self._last_click_error

    def report_fatal(self, reason: str) -> None:
        """上报基础设施故障（截图链路、手柄绑定、桥内异常）。

        只记第一次：后续故障多半是第一个的连锁反应，重复记录会把真正的起因
        埋在噪音里。轮询循环与 run 收尾各查一次，见 run()。
        """
        with self._fatal_lock:
            if self._fatal is not None:
                return
            self._fatal = reason

    def _check_frame_health(self) -> None:
        """截图链路健康度：`frame=None`（采集器已停/未启动）才算基础设施故障。

        WGC 按画面变化出帧：加载页/后台暂停时画面可以长时间不变，帧龄持续增长
        但缓存里仍有最后一帧——这不是采集坏了，继续用最后一帧识别。**「静止多久
        算死」由调用方声明**：导航图自身不判死静止画面（模块沿用总时限兜底），
        启动链通过 run(stall_s=...) 用帧号心跳另行判「无进展」，见 run 的 docstring。
        """
        cap = getattr(self.ctx, "capture", None)
        if cap is None:
            return
        try:
            res = cap.frame_with_age()
        except Exception:  # noqa: BLE001 —— 取帧失败不构成判断依据
            return
        if not isinstance(res, tuple) or not res:
            return
        frame = res[0]
        fid = res[1] if len(res) >= 2 else None
        age = res[3] if len(res) >= 4 else None
        if frame is None:
            self.report_fatal("截图链路中断：无可用帧（采集已停）")
            return
        if isinstance(fid, int) and fid != self._last_frame_id:
            self._last_frame_id = fid
            self._last_frame_at = time.monotonic()
        if isinstance(age, (int, float)) and age > FRAME_STATIC_WARN_MS:
            now = time.monotonic()
            if now - self._last_static_warn >= 10.0:
                self._last_static_warn = now
                self._log(f"[跳转图] 画面已 {age:.0f}ms 无更新（加载页/后台暂停），"
                          "继续使用最后一帧等待", "WARNING", diagnostic=_CAPTURE_STALE_DIAGNOSTIC)

    # ---------- 调试流：导航段的状态与指针快照 ----------

    def _publish_nav(self, node: str, *, phase: str, template=None,
                     score=None, box=None) -> None:
        # 命中才是进展：未命中只说明当前这帧不是这个节点，不构成心跳。
        if phase == "hit":
            self._last_hit_at = time.monotonic()
            ext = self._extend_deadlines.get(node)
            if ext is not None:
                with self._nav_lock:
                    if (self._hit_extend_deadline_s is None
                            or ext > self._hit_extend_deadline_s):
                        self._hit_extend_deadline_s = ext
                        self._hit_extend_node = node
        with self._nav_lock:
            self._nav_state["nav"] = {
                "node": str(node or ""), "phase": phase,
                "template": template, "score": score, "box": box,
            }
        # 当前节点即导航段的阶段标注（B4/A2：预览要能说出"现在在哪一步"）
        seg = self._dbg_seg
        if seg is not None:
            try:
                seg.set_stage(node)
            except Exception:  # noqa: BLE001 —— 标注失败不影响导航
                pass

    def _publish_intent(self, node: str, cx_px: float, cy_px: float,
                        status: str = "pending") -> None:
        with self._nav_lock:
            self._nav_state["intent"] = {
                "point": (float(cx_px), float(cy_px)),
                "label": str(node or ""), "status": status,
                "ts": time.monotonic(),
            }

    def _debug_state(self) -> dict:
        with self._nav_lock:
            return dict(self._nav_state)

    def _debug_pointer(self):
        """PEEP 指针层数据：当前无数据源，恒 None。

        指针层读的是游戏内光标的识别位，那条链路随手柄点击方式一起下线
        （见 `core/clicker.py` 模块说明）；恢复前先接回一个光标观测源。
        """
        return None

    @contextmanager
    def _debug_scope(self, entry: str, *, save: str | None = None):
        """跑图期间压一个导航段：启动链与模块的 UI 步骤共享同一套基线视图。

        **存盘策略的优先级**：调用方显式传入的 ``save`` 最高；没传才继承栈底
        scope 的声明（模块在运行项级声明 `DEBUG_SAVE`，控制器把它传给栈底）。
        内层段若不继承就会吃 `open_segment` 的默认 `"on"`，让模块的 `self`
        声明形同虚设——驾驶时段就会出现 nav 与模块 writer 双写。

        显式覆盖存在的理由：模块可能「UI 导航要图、驾驶不要图」。驾驶侧靠
        `probe()` 不开段天然没有图；UI 侧则用 ``run(..., save="on")`` 声明。
        覆盖必须由调用方显式给出，不能来自默认值——否则「无声明」和「显式 on」
        就无法区分，模块的归属声明又会被架空。
        """
        dbg = getattr(self.ctx, "debug", None)
        seg = None
        if dbg is not None:
            try:
                if save is None:
                    # None = 没有上层声明：沿用 open_segment 的既有默认，并留 DEBUG
                    # 记录，不把 None 当 "on" 传进去（那会让两者无法区分）。
                    save = dbg.scope_save()
                    kwargs = {} if save is None else {"save": save}
                    if save is None:
                        self._log("[跳转图] 无上层存盘声明，导航段按默认策略", "DEBUG")
                else:
                    kwargs = {"save": save}
                seg = dbg.open_segment(
                    "nav", entry, source="pull",
                    save_fps=NAV_SAVE_FPS,
                    pointer=self._debug_pointer,
                    state_provider=self._debug_state,
                    **kwargs)
            except Exception:  # noqa: BLE001 —— 调试流不得阻断导航
                seg = None
        try:
            self._dbg_seg = seg
            yield seg
        finally:
            self._dbg_seg = None
            if seg is not None and dbg is not None:
                try:
                    dbg.close_segment(seg, self._outcome or "failed")
                except Exception:  # noqa: BLE001
                    pass

    # ---------- 装配 ----------

    def add_plugin(self, pipeline_dir: Path, image_dir: Path) -> None:
        """登记一个插件的图与模板目录（在 load() 之前调用）。

        pipeline_dir 可以是目录，也可以是单个 json/jsonc 文件（框架两种都支持）；
        传单个文件可避免把插件里其他用途的 pipeline（如对局回合链）一起装进跳转图。
        """
        if Path(pipeline_dir).exists():
            self._pipeline_dirs.append(Path(pipeline_dir))
        if Path(image_dir).exists():
            self.image_dirs.append(Path(image_dir))

    def load(self) -> bool:
        """加载公共图 + 各模块图，绑定 Tasker。重复调用无副作用。

        多目录经 _post_pipeline_merged（互指真源合并单次 post）。
        """
        if self._loaded:
            return True
        # 句柄只在 shutdown 里置空，而 _loaded 置真后不复位：能走到这里的加载
        # 必然发生在销毁之前，两个句柄都还在。
        assert self._resource is not None and self._tasker is not None
        if not _post_pipeline_merged(self._resource, self._pipeline_dirs, "跳转图",
                                     group_id=self._log_gid):
            return False
        self._tasker.add_context_sink(PipelineLogger())
        self.ctx.bind_tasker(self._tasker, self._resource)
        self._loaded = True
        self._log(f"[跳转图] 已加载 {len(self._pipeline_dirs)} 个图目录、"
                  f"{len(self.image_dirs)} 个模板目录")
        return True

    # ---------- 桥要用的宿主能力（截图/点击都收口到这里）----------

    def node_spec(self, name: str) -> dict | None:
        """取真源节点的原始定义（框架已解析的 dict），供**不在路由里**的消费者复用规格。

        用于「一份识别规格多处共用」：规格只写在图里一次，节点序里的消费者按名引用
        （`Or` 子项），而像崩溃层退路这种不参与路由的代码只能走这里把同一份参数取回来。
        节点不存在或图未加载返回 None——调用方按「没有规格」降级，不要替它编默认值。
        """
        if self._resource is None:
            return None
        return self._resource.get_node_data(name)

    def frame(self):
        """取一帧供识别。WGC 后端本身就是读中心采集器的缓存帧（零阻塞），
        所以这里不再自设 TTL 缓存——缓存会和框架的节点重试节奏打架：
        反复喂同一张旧帧，页面真切换了也看不出来，只能干等到 timeout。"""
        self._last_frame = self.ctx.capture.screenshot()
        return self._last_frame

    def probe_frame(self):
        """只读取帧：走带帧标识的入口，**转成 BGR** 后交给框架识别。

        两个理由，都是实测出来的：
          1. `capture.frame_with_age()` 返回 RGB，而 `TemplateRecognizer.analyze`
             对 `argv.image` **无条件** `BGR→RGB`（框架注入帧的契约是 BGR）。直接
             喂 RGB 会二次错色；A0 在这两个锚点上恰好判定不变，但不能依赖巧合。
          2. 用 `frame_with_age` 而不是 `screenshot`：一次调用同时拿到帧、帧号、
             采集时刻，识别与事后对齐用的是**同一帧**（A0-2 等价性的前提）。
        """
        rgb, _fid, _ts, _age = self.ctx.capture.frame_with_age()
        if rgb is None:
            return None
        import cv2
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)

    def _commit_probe(self, probe_id: str, *, outcome: ProbeOutcome,
                      error: str = "") -> bool:
        """提交一次识别结论。**只接受仍为 pending 的记录**。

        这是迟到回写的唯一闸门：超时把记录置 `stale` 后，在途回调再来提交会因
        状态不符被丢弃。只标记不检查等于没标记——A0 实测：无检查时迟到回写能把
        `stale` 复活成 `completed`。
        """
        with self._probe_lock:
            rec = self._probe_records.get(probe_id)
            if rec is None or rec.status != "pending":
                return False
            rec.outcome = outcome
            rec.error = error
            rec.status = "completed"
            return True

    def frame_size(self) -> tuple[int, int]:
        """识别帧尺寸：动作桥用它把像素框换算成 Clicker 要的归一化坐标。"""
        if self._last_frame is None:
            return (0, 0)
        H, W = self._last_frame.shape[:2]
        return (W, H)

    def cursor_pos(self) -> tuple[float, float] | None:
        """游戏光标在截图帧中的归一化位置（`mask_cursor` 遮挡过滤用）：当前恒 None。

        这条数据源是手柄光标导航器的识别位，已随手柄点击方式下线（见
        `core/clicker.py` 模块说明）。识别节点按「无光标」处理，`mask_cursor`
        因此不再过滤——真值接回来之前，不要把它当可用防线。
        """
        return None

    def click(self, cx: float, cy: float, box_norm, timeout_s: float) -> bool:
        """执行一次点击并等结果。模式与意图每次同步（设置页可热切）。

        只有一条通路：交给 Clicker 按当前方式执行（前台鼠标或后台消息），三种方式
        都在提交时同步完成。按键替代点击改走 `press_gamepad_button` /
        `MaaRM_Input` 的 button 分支——本方法不按键。

        失败原因写入 `last_click_error`，动作桥据此区分可重试（前台守卫、执行失败）
        与停止在途（stopped）——后者不能靠 on_error 重试掩盖。
        """
        self._last_click_error = ""
        if not self.ctx.lifecycle.running:
            # 停止在途：投递前判停（与 run()/probe() 同口径）。停止受理完成后投出去的
            # 点击等于「继续操作游戏」，会把收尾等待拖到超时，也会点掉不该点的东西。
            self._last_click_error = "stopped"
            return False
        clicker = self._ensure_clicker()
        clicker.set_mode(self.ctx.click_mode)
        clicker.set_intent(self.ctx.intent_mode)
        if clicker.need_foreground and not is_foreground(self.ctx.hwnd):
            # 前台(鼠标)模式不抢前台护栏：游戏不在
            # 前台时 SendInput 会点到该屏幕位置最上的其他窗口（落点看似「完全
            # 不对」）。取消本次点击，节点走 on_error 回 dwell 按 rate_limit 重试。
            self._last_click_error = "not_foreground"
            now = time.monotonic()
            if now - self._last_fg_warn >= self.FOREGROUND_WARN_S:
                self._last_fg_warn = now
                self._log("[v4] 游戏窗口非前台，取消本次点击（安全策略：不抢前台；"
                          "可切后台(消息)方式或把游戏带到前台）", "WARNING")
            return False
        if not clicker.submit_click(cx, cy, box=box_norm):
            self._last_click_error = "submit"
            return False
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not self.ctx.lifecycle.running:
                self._last_click_error = "stopped"
                return False
            res = clicker.consume_result()
            if res is not None:
                ok = bool(res.get("ok"))
                if not ok:
                    self._last_click_error = "navigate"
                return ok
            time.sleep(self.CLICK_POLL_S)
        self._last_click_error = "navigate"
        return False

    def drag(self, from_cx: float, from_cy: float, to_cx: float, to_cy: float,
             duration_ms: int) -> bool:
        """执行一次拖拽并等结果。模式与意图每次同步（设置页可热切）。

        与 click 共用 Clicker 与失败原因槽；前台模式同样不抢前台。内置 Swipe 在
        v4 控制器下全部占位（假成功），列表滚动只能走这条真实输入通道。
        """
        self._last_click_error = ""
        if not self.ctx.lifecycle.running:
            self._last_click_error = "stopped"
            return False
        if self.ctx.click_mode == "bg_winpos":
            # bg_winpos 承诺「游戏动、鼠标不动」，连续拖动无法维持这个语义；
            # 拒绝而不是偷偷移动光标，用户需要显式切到前台或 bg_cursor 模式。
            self._last_click_error = "mode_unsupported"
            now = time.monotonic()
            if now - self._last_drag_mode_warn >= self.FOREGROUND_WARN_S:
                self._last_drag_mode_warn = now
                self._log("[v4] 后台移窗口模式不支持拖拽，请切换「前台」或"
                          "「后台(鼠标动)」模式", "WARNING")
            return False
        clicker = self._ensure_clicker()
        clicker.set_mode(self.ctx.click_mode)
        clicker.set_intent(self.ctx.intent_mode)
        if clicker.need_foreground and not is_foreground(self.ctx.hwnd):
            self._last_click_error = "not_foreground"
            now = time.monotonic()
            if now - self._last_fg_warn >= self.FOREGROUND_WARN_S:
                self._last_fg_warn = now
                self._log("[v4] 游戏窗口非前台，取消本次拖动（安全策略：不抢前台；"
                          "可切后台(消息)方式或把游戏带到前台）", "WARNING")
            return False
        if not clicker.submit_drag(
            from_cx, from_cy, to_cx, to_cy, duration_ms=duration_ms,
            # should_abort 的语义是「返回 True = 需要中止」；running=True 表示
            # 继续运行，必须取反。传反会在按下后第一拍就抬键，退化成一次点击。
            should_abort=lambda: not self.ctx.lifecycle.running,
        ):
            self._last_click_error = "submit"
            return False
        deadline = time.monotonic() + self.CLICK_TIMEOUT_S
        while time.monotonic() < deadline:
            if not self.ctx.lifecycle.running:
                self._last_click_error = "stopped"
                return False
            res = clicker.consume_result()
            if res is not None:
                ok = bool(res.get("ok"))
                if not ok:
                    self._last_click_error = "navigate"
                return ok
            time.sleep(self.CLICK_POLL_S)
        self._last_click_error = "navigate"
        return False

    def _ensure_clicker(self) -> Clicker:
        if self._clicker is None:
            self._clicker = Clicker(self.ctx.hwnd, self.ctx.click_mode)
        return self._clicker

    def press_gamepad_button(self, button, duration: float = 0.15) -> bool:
        """按一个手柄键：当前**不支持**，恒返回 False。

        按键通路依赖手柄光标导航器（共用同一虚拟设备与租约），那条链路已随手柄
        点击方式一起下线（见 `core/clicker.py` 模块说明）。保留本方法只为让
        `MaaRM_Input` 的 button 分支走 on_error 而不是抛 AttributeError——
        节点仍会明确报「按键未执行」，不会静默成功。
        """
        return False

    # ---------- 跑图 ----------

    def probe(self, node: str, *, budget_s: float | None = None) -> ProbeOutcome:
        """只读页面识别：**不点、不导航、不开调试段、不持手柄租约**。

        与 `run()` 的分工是调用语义，不是性能开关：`run()` 表达「执行一段导航」，
        `probe()` 表达「问一句页面在不在」。同一个真源节点两边都能跑，但只有
        `run()` 会进 `_debug_scope`（开 nav 段、按段策略落盘）。

        三态返回见 `ProbeOutcome`。只有完成的识别才给出 `HIT` / `MISS`；停止、
        无回执、桥异常、缺帧和超时收摊都归 `NOT_READY`（本次未取得结果），
        上层不得按「页面不在」去重试或续跑。

        串行前提：同一实例上 `run()` / `probe()` 不得重叠，由调用方保证（模块
        单线程驾驶流程）。这里不加串行锁，锁只保护结果记录的状态转换。
        """
        # 投递前判停，与 run() 同口径：停止在途（或刚受理完成）时框架收下的探测
        # 也是全新任务——「stopping 期间框架忽略新任务」只覆盖请求在途窗口。返回
        # NOT_READY 而非 MISS：这次根本没查成，上层不得按「页面不在」去重试或续跑。
        if not self.ctx.lifecycle.running:
            return ProbeOutcome.NOT_READY
        if not self.load():
            return ProbeOutcome.NOT_READY
        tasker = self._tasker
        if tasker is None:
            return ProbeOutcome.NOT_READY
        # 入口硬门控：stopping 期间框架会**忽略**新任务（A0 实测 `ignore new post`）。
        # 这时若仍「建记录 → 提交 → 等待 → 超时」，只是把已知的框架行为包装成一次
        # 无意义的任务尝试，还会让上层误以为「查了但没查到」。故直接拒绝，不建记录。
        if bool(getattr(tasker, "stopping", False)):
            return ProbeOutcome.NOT_READY
        if budget_s is None:
            budget_s = PROBE_BUDGET_S

        probe_id = uuid.uuid4().hex
        with self._probe_lock:
            # 能走到这里说明 stopping 已为 False：确认框架空闲，清掉上一次留下的墓碑。
            dead = [k for k, v in self._probe_records.items() if v.status == "stale"]
            for k in dead:
                del self._probe_records[k]
            self._probe_records[probe_id] = _ProbeRecord()

        override = {PROBE_ENTRY: {
            "recognition": {"type": "DirectHit"},
            "action": {"type": "Custom", "param": {
                "custom_action": PROBE_ACTION_NAME,
                # 必须传 dict：传 json 字符串会被框架二次编码（A0 实测）
                "custom_action_param": {"probe_id": probe_id, "node": node},
            }},
            "rate_limit": 0,
            # **pre/post_delay 必须显式归零**：不写就吃框架默认各 200ms，
            # 一次「只读看一眼」白等 400ms。实测这会把驾驶主循环从 20Hz
            # 压到 1.1Hz（每拍两次查询 = 800ms），进而让深度帧 100% 超龄、
            # 视角确认失败。真源里的锚点节点同样是显式零节拍。
            "pre_delay": 0,
            "post_delay": 0,
            "timeout": 1000,
        }}
        try:
            job = tasker.post_task(PROBE_ENTRY, pipeline_override=override)
        except Exception as exc:  # noqa: BLE001 —— 提交失败按未就绪，不抛给驾驶主循环
            with self._probe_lock:
                self._probe_records.pop(probe_id, None)
            self._log(f"[只读识别] 提交失败（{node}）：{type(exc).__name__}: {exc}", "WARNING")
            return ProbeOutcome.NOT_READY
        self._job = job  # stop()/shutdown() 要能等到它收摊

        if _wait_job_settled(job, budget_s):
            with self._probe_lock:
                rec = self._probe_records.pop(probe_id, None)
            if rec is None or rec.status != "completed":
                # 桥没提交：任务失败、节点没跑到入口，或桥被框架丢弃。
                # 这次没有取得「页面在不在」的证据，不能按未命中驱动退路。
                self._log(f"[只读识别] 任务结束但桥无回执（{node}），本次未取得结果", "DEBUG")
                return ProbeOutcome.NOT_READY
            if rec.error:
                self._log(f"[只读识别] 未取得识别结果（{node}）：{rec.error}", "DEBUG")
            return rec.outcome or ProbeOutcome.NOT_READY

        # 超时：先失效（让在途回调的提交作废），再收摊。顺序不可换。
        with self._probe_lock:
            rec = self._probe_records.get(probe_id)
            if rec is not None:
                rec.status = "stale"
        settled = self._stop_framework("probe-timeout", settle_timeout_s=PROBE_SETTLE_TIMEOUT_S)
        still_stopping = bool(getattr(tasker, "stopping", False))
        if settled and not still_stopping:
            with self._probe_lock:
                self._probe_records.pop(probe_id, None)
            # 已收摊只说明框架空闲，页面状态仍未知：不是一次有效未命中。
            self._log(f"[只读识别] 探测超时且已收摊（{node}），本次未取得结果", "DEBUG")
            return ProbeOutcome.NOT_READY
        # 收摊没确认：墓碑保留（不删），等下一次确认空闲时清；上层按未就绪处理，
        # 不得当作 miss 去重试——重试只会被框架忽略。
        self._log(f"[只读识别] 框架未收摊（{node}），本次未取得结果", "WARNING")
        return ProbeOutcome.NOT_READY

    def run(self, entry: str, reached: str | None = None, *,
            deadline_s: float | None = None, save: str | None = None,
            terminals: dict[str, str] | None = None,
            stall_s: float | None = None,
            extend_deadlines: dict[str, float] | None = None) -> bool:
        """跑一条以 entry 为起点的图，阻塞到图结束、失败、停止或超时。

        reached：终点确认节点名。图"跑完"不等于"跑对"——中间节点超时后框架
        也可能正常收尾，所以要求那个确认页面的识别节点真的 completed 才算到位。

        deadline_s：整轮总时限（秒）。汇聚节点的 `timeout: -1` 表示永不放弃，
        没有这个上限时一次卡死就会永久占住 worker 线程。

        save：本次导航段的存盘策略（`"on"` / `"self"` / `"off"`）。**不传 = 继承
        栈底 scope 的模块声明**；显式传才覆盖。用途是让模块做到「UI 导航要图、
        驾驶不要图」——驾驶侧走 `probe()`（不开段，天然无图），UI 侧在这里声明。

        terminals：**多个终点**的「节点名 → 结局标签」。一条图不一定只有一种正常
        收尾：例如启动链里「点掉重启提示」也是按设计结束，但语义不是「到大厅」。
        命中某终点（且 job 成功）时记该标签、返回 False——调用方据此接续，不必
        再从日志或画面反推。判定先于 reached：两者同时完成时以终点标签为准。

        stall_s：无进展判据（秒）。**默认不启用**：模块沿用总时限兜底，只有显式
        传入的调用方（启动链）才用短得多的窗口判死。心跳取「WGC 帧号变化」与
        「节点命中」二者较晚者——装载慢但画面在动、或画面冻住但还能认出页面，
        都不算无进展；只有画面冻住且认不出东西才判 stalled。

        extend_deadlines：可选「节点名 → 放宽后的整轮总时限（秒，自本次 run 起算）」。
        命中声明节点时只放大不缩小 `deadline_s`，供启动链识别到游戏内资源检查/合并
        等待页时切到更宽的兜底预算；结果同步暴露在 `last_extended_deadline_s`。

        结局写入 `last_outcome`，判定顺序（确定性，不依赖线程调度）：
          1. 已记录 fatal            → task_failed（job 的成功状态不能覆盖它）
          2. 图加载失败               → load_failed
          3. 先观测到用户停止         → stopped
          4. 先观测到总时限到期       → deadline
          5. 先观测到无进展（仅启用时）→ stalled
          6. 任务成功且命中声明过的终点 → 该终点的标签
          7. 任务成功且终点节点完成   → reached
          8. 其余                     → task_failed
        停止与时限在同一轮轮询里同时成立时取 stopped（用户显式动作优先于计时器）。
        轮询可能输给 `job.done`（停止请求受理后句柄先变 done，循环带着
        interrupted=None 退出）：退出后补判一次 `lifecycle.running`，已停即按
        stopped 记——补上这条，判定顺序才真正不依赖调度竞争。

        手柄租约只在跑图期间持有：跑图结束立刻归还，模块外层的
        reset_device()（销毁手柄复位）才不会被租约不变量挡住。

        串行前提：同实例上 `run()` / `probe()` 互不重叠由调用方保证，core 不加串行锁。
        """
        self._outcome = None
        with self._fatal_lock:
            self._fatal = None
        with self._nav_lock:
            self._extend_deadlines = {
                name: max(0.0, float(sec))
                for name, sec in (extend_deadlines or {}).items()
            }
            self._hit_extend_deadline_s = None
            self._hit_extend_node = None
            self._last_extended_deadline_s = None
        # 投递前判停（门，不是失败后的判据）：停止请求受理完成后框架收下的任何
        # 新任务都是全新正常任务——「stopping 期间框架忽略新任务」只覆盖请求在途
        # 窗口，受理完成 stopping 即归零。停止在途还起跑，等于在用户叫停后继续
        # 操作游戏，并把收尾等待拖到超时（2026-11-27 真机日志 20261127_230258）。
        if not self.ctx.lifecycle.running:
            self._outcome = "stopped"
            self._log("[跳转图] 停止在途，不起跑", "DEBUG")
            return False
        if not self.load():
            self._outcome = "load_failed"
            self._log(f"[跳转图] 图加载失败：「{entry}」未起跑", "ERROR")
            return False
        assert self._tasker is not None  # load() 成功即执行器已就位且未被销毁
        start_at = time.perf_counter()
        effective_deadline_s = (
            max(0.0, float(deadline_s)) if deadline_s is not None else None
        )
        deadline_at = (
            start_at + effective_deadline_s
            if effective_deadline_s is not None
            else None
        )

        def _sync_extended_deadline() -> None:
            nonlocal deadline_at, effective_deadline_s
            if deadline_at is None:
                return
            with self._nav_lock:
                ext_s = self._hit_extend_deadline_s
                ext_node = self._hit_extend_node
            if ext_s is not None and (
                effective_deadline_s is None or ext_s > effective_deadline_s
            ):
                effective_deadline_s = ext_s
                deadline_at = start_at + ext_s
                self._last_extended_deadline_s = ext_s
                self._log(
                    f"[跳转图] 命中「{ext_node}」，等待总上限放宽至 {ext_s:.0f}s",
                    "INFO",
                )

        interrupted: str | None = None  # fatal / stopped / deadline / stalled
        last_health = 0.0
        # 心跳从起跑时刻算起：起跑本身是进展，别让上一段跑图的旧时间戳误判无进展。
        self._last_frame_at = time.monotonic()
        self._last_hit_at = self._last_frame_at
        progress_at = self._last_frame_at
        stall_age = 0.0
        # 手柄租约只在跑图期间持有：结束立刻归还，模块外层的 reset_device()
        # （销毁手柄复位）才不会被「有活跃租约禁止断开设备」这条不变量挡住。
        with ExitStack() as stack:
            stack.enter_context(self._debug_scope(entry, save=save))
            # 逐节点过程行只写文件、不上面板（面板降噪）：失败会转化成下方的
            # 终点确认 WARNING 或调用方的「步骤未到位」WARNING，面板不缺信号。
            self._log(f"[跳转图] 起跑「{entry}」", "DEBUG")
            # 上一轮任务的节点记录会留在 Tasker 里，而终点判定走 get_latest_node(name)：
            # 不清缓存，上一段跑图完成过的同名节点会被算进本轮。2026-12-10 车队经理
            # 第二场就是这样卡死的——上一段 race_boot 完成过「一场完成」，下一段 boot
            # 明明停在选对手页，却被判成残留结算，整轮空转重试。清掉后 latest node
            # 只可能来自本轮任务，terminals/reached 的判定语义才与 docstring 一致。
            self._tasker.clear_cache()
            job = self._tasker.post_task(entry)
            self._job = job  # stop()/shutdown() 要能等到它收摊，不能只留局部变量
            # 完成轮询用**自适应短间隔**（见 RUN_POLL_MIN_S 的注释）：毫秒级完成的图
            # 立刻返回，长图靠退避上限兜住 CPU。中断检查每轮都做，语义不变。
            delay = RUN_POLL_MIN_S
            try:
                while not job.status.done:
                    now = time.perf_counter()
                    # 无进展判据要心跳比窗口细：否则「窗口 0.25s、心跳 0.5s」这种组合会
                    # 把一直在动的画面误判成静止。启用时按 0.1s 取帧号（读的是缓存，
                    # 成本可忽略）；未启用时沿用 0.5s 只做健康度告警。
                    health_gap = 0.1 if stall_s is not None else 0.5
                    if now - last_health >= health_gap:
                        last_health = now
                        self._check_frame_health()
                    if self._fatal is not None:
                        interrupted = "fatal"
                        break
                    # 先判停止再判时限：同一轮同时成立时取 stopped（显式动作优先于计时器）。
                    if not self.ctx.lifecycle.running:
                        interrupted = "stopped"
                        break
                    _sync_extended_deadline()
                    if deadline_at is not None and now >= deadline_at:
                        interrupted = "deadline"
                        break
                    if stall_s is not None:
                        # 心跳 = 「画面在动」与「认出了东西」取较晚者，见 run 的 docstring
                        progress_at = max(self._last_frame_at, self._last_hit_at)
                        stall_age = time.monotonic() - progress_at
                        if stall_age >= float(stall_s):
                            interrupted = "stalled"
                            break
                    time.sleep(delay)
                    delay = min(delay * 2, RUN_POLL_MAX_S)
                if interrupted is None:
                    _sync_extended_deadline()
            finally:
                with self._nav_lock:
                    self._extend_deadlines = {}
            if interrupted is None and not self.ctx.lifecycle.running:
                # 判定顺序补判（见 docstring）：job.done 抢在轮询前退出时，
                # 这里把被停止的任务兜回 stopped，不落到 ok=job.succeeded。
                interrupted = "stopped"
            if interrupted is not None:
                # 停止请求完成 ≠ 任务句柄结束：两者都确认后再返回。调用方
                # 紧接着就进收尾，若此时框架 worker 仍在收摊，随后销毁
                # C 句柄会撞上仍在活动的回调（0xC0000005，MaaFramework.dll）。
                self._stop_framework(f"run-{interrupted}")
            # job 已结束也要复查 fatal：动作桥可能在最后一刻记录故障，
            # 不能让 job 的成功状态把它盖掉。
            fatal = self._fatal
            if fatal is not None:
                self._outcome = "task_failed"
                self._log(f"[跳转图] 基础设施故障，终止跑图: {fatal}", "ERROR")
                return False
            if interrupted == "stopped":
                self._outcome = "stopped"
                self._log("[跳转图] 收到停止信号，已中断跑图")
                return False
            if interrupted == "deadline":
                self._outcome = "deadline"
                lim = (
                    f" {effective_deadline_s:.0f}s"
                    if effective_deadline_s is not None
                    else ""
                )
                self._log(f"[跳转图] 超过总时限{lim}，停止导航", "ERROR")
                return False
            if interrupted == "stalled":
                # 与 deadline 是两种诊断：这条说明「画面冻住且认不出东西」，
                # 而不是「慢但一直在动」。日志里带秒数，便于对补丁日/长装载判断。
                self._outcome = "stalled"
                window = f" {float(stall_s):.0f}s" if stall_s is not None else ""
                self._log(f"[跳转图] 无进展 {stall_age:.0f}s"
                          f"（画面未更新且无节点命中，窗口{window}），"
                          "停止导航", "ERROR")
                return False
            ok = bool(job.succeeded)
            if ok and terminals:
                for name, label in terminals.items():
                    node = self._tasker.get_latest_node(name)
                    if node and node.completed:
                        # 按设计收在另一个终点：job 成功，但语义不是「到大厅」。
                        # 返回 False 让调用方走它自己的接续路径（重启衔接）。
                        self._outcome = label
                        self._log(f"[跳转图] 按计划收在「{name}」（结局 {label}），"
                                  "交由调用方接续", "INFO")
                        return False
            if ok and reached:
                node = self._tasker.get_latest_node(reached)
                ok = bool(node and node.completed)
                if not ok:
                    self._log(f"[跳转图] 终点确认节点「{reached}」未命中，判为未到位", "WARNING")
            self._outcome = "reached" if ok else "task_failed"
            self._log(f"[跳转图] 「{entry}」{'完成' if ok else '失败'}", "DEBUG")
            return ok

    def request_stop(self) -> None:
        """只投递停止请求，不等待收摊。

        给「模块停止」这类**不能阻塞调用方**的入口用：那里通常是 GUI 的请求
        线程，等在这里会让一次停止请求独占该线程，界面看着像没反应。真正的
        等待由跑图线程在中断路径上完成。
        """
        self._send_stop_request()

    def _send_stop_request(self):
        """投递停止请求（按任务代次去重）。返回本次投递的句柄，无需投递则 None。

        post_stop 只覆盖投递时在跑的任务，去重判据因此是「当前任务是否已被上次
        停止请求覆盖」，不是「本轮是否投过」：同一任务重复投递的句柄不会推进，
        只会白等满一个超时（真机日志实测 10s）；停止之后又投出的新任务是新的
        代次，需要自己的停止请求（上层另有投递前判停门，这里按代次兜底）。
        """
        if self._tasker is None:  # 已 shutdown：停止路径幂等
            return None
        job = self._job
        if job is None or job.done:
            # 任务已结束（或从未起跑）：没有可停的东西，投出去的请求没人消费
            return None
        with self._stop_lock:
            if job is self._stop_covered_job:
                return None
            self._stop_covered_job = job
        try:
            return self._tasker.post_stop()
        except Exception:  # noqa: BLE001 —— 未起跑时停止是正常路径
            return None

    def _stop_framework(self, reason: str = "stop", *,
                        settle_timeout_s: float | None = None) -> bool:
        """发停止请求并等两个句柄收摊（有界）。销毁 C 句柄前必须走到这里。

        停止请求完成 ≠ 任务结束。后续 cleanup 会销毁句柄，销毁时必须确保框架
        worker 已收摊，否则撞上仍在活动的回调（0xC0000005，MaaFramework.dll）。
        等待带期限：无限等会把「停止中」变成永不结束。

        返回值 = **是否确认收摊**。False 表示等待超时、worker 可能仍在活动，
        调用方据此决定「不销毁」（见 shutdown）。

        settle_timeout_s：等收摊的上限（秒），缺省 `STOP_SETTLE_TIMEOUT_S`。
        `probe()` 传更短的值——一次页面查询的超时不该变成十秒级停顿。

        两条免发条件——停止请求只对**正在跑的任务**有意义：
          - 任务已结束（或从未起跑）：没有可停的东西，请求发出去也没人消费；
          - 当前任务已被上次停止请求覆盖：停止会从模块停止路径与跑图线程两处
            并发触发，同一任务重复投递的句柄不会推进，只会白等满一个超时
            （真机日志实测 10s）。
        """
        settled = True
        stop_job = self._send_stop_request()
        job = self._job
        # 请求可能是别的线程投递的（模块停止路径），这里同样要等任务收摊：
        # 销毁 C 句柄的前提是框架 worker 已经退出，与谁发的请求无关。
        if job is not None and not job.done and not _wait_job_settled(job, settle_timeout_s):
            self._log(f"[跳转图] 任务句柄超时未结束（来源 {reason}），仍继续收尾", "WARNING")
            settled = False
        if stop_job is not None and not _wait_job_settled(stop_job, settle_timeout_s):
            self._log(f"[跳转图] 停止请求超时未完成（来源 {reason}），仍继续收尾", "WARNING")
            settled = False
        return settled

    def stop(self) -> bool:
        """中断在跑的图并等框架收摊（模块 stop 里调用）。幂等。

        返回 False = 框架 worker 未在期限内退出。
        """
        return self._stop_framework("module-stop")

    def shutdown(self) -> bool:
        """释放点击器并显式销毁框架句柄（模块 cleanup / 步骤会话收尾里调用）。

        销毁时机必须由这里定，不能留给垃圾回收：这些是 C 句柄对象，析构时
        调 MaaFramework 的 destroy，而 destroy 不等框架内部 worker 收摊。
        留给收尾阶段的全堆回收时，回收顺序与时刻都由回收器决定——任务执行器、
        资源、控制器谁先被收、当时 worker 还在不在，全不可控 → 0xC0000005
        （MaaFramework.dll）。顺序固定为「任务执行器 → 资源」，置空即析构。

        **返回 False 表示框架没能在期限内收摊，此时一律不销毁**：销毁仍在被原生
        线程使用的对象比泄漏更糟。调用方据此把状态标成污染并拒绝后续任务。
        """
        # 先停框架任务：停完不会再有动作回调进点击器；顺序颠倒的话，
        # 销毁句柄时可能正撞上仍在活动的框架 worker。
        if not self.stop():
            self._log("[跳转图] 框架未收摊，保留句柄不销毁（需重启程序）", "ERROR")
            return False
        self._clicker = None
        self._destroy_framework()
        return True

    def _destroy_framework(self) -> None:
        """按序销毁框架句柄（先销毁依赖者）。幂等。"""
        self._job = None      # 句柄先放：任务句柄引用已销毁的执行器没有意义
        tasker, self._tasker = self._tasker, None
        del tasker
        resource, self._resource = self._resource, None
        del resource


# ==================================================================
#  v4 执行通路（P2a-Q4）：v4 真源图跑在 MaaFW Tasker 上，帧注入控制器
# ==================================================================

STALE_FRAME_MS = 500.0  # 帧新鲜度守卫阈值：超过该时长没有新帧即判帧过期


class FrameStaleError(RuntimeError):
    """帧缺失或超过新鲜度阈值——框架按节点 on_error 处理，绝不拿旧帧识别。"""


class WgcapController(CustomController):
    """v4 帧注入控制器（宪法 6：帧只从中心缓存来，引擎永不自截帧）。

    screencap() 读 CaptureAdapter 的 WGC 缓存帧（RGB→BGR 适配框架契约）。
    只有帧缺失（采集器未运行）才抛 FrameStaleError；帧龄超限只告警并复用最后
    一帧——WGC 对静止画面不出新帧，加载页/后台暂停时这是正常状态。
    点击/按键等动作一律成功返回——真实动作走 MaaRM_Click → Clicker（手柄导航
    协议），不经框架输入通道。
    """

    def __init__(self, capture, *, stale_ms: float = STALE_FRAME_MS):
        super().__init__()
        self._capture = capture
        self._stale_ms = float(stale_ms)
        self._stale_warn_at = 0.0
        self.last_frame_id = 0

    def screencap(self):
        import numpy as np

        frame, fid, _ts, age = self._capture.frame_with_age()
        if frame is None:
            raise FrameStaleError("帧缺失：采集器未运行")
        if age > self._stale_ms:
            now = time.monotonic()
            if now - self._stale_warn_at >= 10.0:
                self._stale_warn_at = now
                logger.log(f"[跳转图] 画面已 {age:.0f}ms 无更新（加载页/后台暂停），"
                           "继续使用最后一帧", "WARNING",
                           fields={"layer": "detail", "diagnostic": _CAPTURE_STALE_DIAGNOSTIC})
        self.last_frame_id = int(fid)
        return np.ascontiguousarray(frame[:, :, ::-1])  # RGB → BGR（框架契约）

    # ---- 框架要求的输入接口：真实动作走 MaaRM_Click，这里全部成功占位 ----

    def connect(self):
        return True

    def connected(self):
        return True

    def request_uuid(self):
        return "maarm-nav-graph-v4"

    def start_app(self, intent):
        return True

    def stop_app(self, intent):
        return True

    def click(self, x, y):
        return True

    def swipe(self, x1, y1, x2, y2, duration):
        return True

    def touch_down(self, contact, x, y, pressure):
        return True

    def touch_move(self, contact, x, y, pressure):
        return True

    def touch_up(self, contact):
        return True

    def click_key(self, keycode):
        return True

    def input_text(self, text):
        return True

    def key_down(self, keycode):
        return True

    def key_up(self, keycode):
        return True
