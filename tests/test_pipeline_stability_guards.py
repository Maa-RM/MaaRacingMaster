# -*- coding: utf-8 -*-
"""稳定性配置的静态回归锁：未知页 OCR 节流 + 落地确认连续命中。

两条都不是模板匹配实现，而是 pipeline 结构：
- 启动链的未知页文字兜底必须经节流门，不能直接挂在汇聚节点每轮候选里；
- 一步到位的落地确认锚点必须带 `pre_wait_freezes`（原生连续命中）。
"""
from __future__ import annotations

import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STARTUP = REPO / "maaracing_master" / "core" / "resources" / "startup" / "pipeline.json"
INFINITE = (REPO / "maaracing_master" / "plugins" / "infinite_drive"
            / "resources" / "pipeline" / "infinite_drive.json")
MANAGER_DAILY = (REPO / "maaracing_master" / "plugins" / "manager_daily"
                 / "resources" / "pipeline" / "manager_daily.json")

STEP_CONFIRMS = [
    "infinite_drive.__confirm.比赛页",
    "infinite_drive.__confirm.娱乐玩法页",
    "infinite_drive.__confirm.模式页",
    "infinite_drive.__confirm.准备页",
    "infinite_drive.__confirm.卡牌选择",
    "infinite_drive.__confirm.结算页",
    "infinite_drive.__confirm.放弃确认框",
    "infinite_drive.__confirm.选车页",
    "infinite_drive.__confirm.设置页",
    "infinite_drive.__confirm.退出确认框",
]


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_startup_advance_is_gated() -> None:
    graph = _load(STARTUP)
    nxt = graph["startup.boot"]["next"]
    assert "startup.advance.gate" in nxt
    assert "startup.advance" not in nxt, "未知页 OCR 不能直接挂在汇聚节点每轮候选里"
    gate = graph["startup.advance.gate"]
    # 兜底未命中必须能回到汇聚节点：只写 advance 一条会让门等超时后把整张图带死。
    # 重启提示排第一：它可能正是在门那 1.2 秒延时里才弹出来，先查 advance 就会被
    # 「确认」白名单点掉，进程退出后无人重拉。返回箭头排在文字识别之后：OCR 认不出
    # 图形，但文字按钮更精准，先试它不让既有兜底降级。
    assert gate["next"] == [
        "startup.restart.confirm", "startup.advance", "startup.popup.exit", "startup.boot"]
    assert gate["on_error"] == ["startup.boot"]


def test_startup_exit_controls_stay_out_of_main_candidates() -> None:
    """退出控件（返回箭头 / 主页按钮）只能从兜底门出手，搜索区限左上角控件区。

    它们不进主候选表的原因：大厅、活动页与比赛页每轮都会评估候选，误命中就变成
    日常误点；走兜底门只在「已知页面全部落空」时出手。
    """
    graph = _load(STARTUP)
    exit_node = graph["startup.popup.exit"]
    for name in ("startup.boot", "startup.hall.confirm.1",
                 "startup.hall.confirm.2", "startup.hall.confirm.3"):
        assert "startup.popup.exit" not in graph[name]["next"], name
    assert exit_node["next"] == ["startup.boot"]
    assert exit_node["on_error"] == ["startup.boot"]

    # 识别规格住在纯锚点节点里（识别件统一走桥 + 规格单一真源），退出节点按名引用它；
    # 断言的仍是同一组不变量：搜索区不出左上控件区、门槛不放宽。
    assert exit_node["recognition"]["type"] == "Or"
    # 返回排在主页前 = 优先级：能退一级就不直接跳大厅（中途跳主页等于放弃本轮）
    assert exit_node["recognition"]["param"]["any_of"] == [
        "startup.spec.back", "startup.spec.home"]
    for name, tpl in (("startup.spec.back", "common_back.png"),
                      ("startup.spec.home", "common_home.png")):
        spec = graph[name]
        assert spec["attach"]["_anchor_only"] is True
        param = spec["recognition"]["param"]["custom_recognition_param"]
        assert param["templates"] == [tpl]
        rect = param["rect"]
        assert rect[2] <= 0.15 and rect[3] <= 0.11, f"搜索区越出左上控件区: {rect}"
        # 模板都是紧裁的本体（跨页同分），门槛按弹窗模板的通用口径，别为兼容旧图放宽
        assert param["threshold"] >= 0.85


def test_hall_anchor_requires_bottom_bar() -> None:
    """「到大厅」必须是「比赛按钮在 且 底栏在」：展示态（车展动画）比赛按钮还在、
    底栏整条消失，只认按钮就会把「还不能干活的主页」判成大厅，随后去点底栏落空。"""
    graph = _load(STARTUP)
    anchor = graph["startup.anchor.hall_race"]
    assert anchor["recognition"]["type"] == "And"
    assert anchor["recognition"]["param"]["all_of"] == [
        "startup.spec.race_btn", "startup.spec.hall_bar"]
    for name in ("startup.spec.race_btn", "startup.spec.hall_bar"):
        assert graph[name]["attach"]["_anchor_only"] is True
        assert graph[name]["action"]["type"] == "DoNothing"
    bar = graph["startup.spec.hall_bar"]["recognition"]["param"]["custom_recognition_param"]
    assert "经营" in bar["expected"] and "车库" in bar["expected"]
    # 底栏只在屏幕底部一条窄带里，搜索区放宽会把地图/车库页的文字也算进来
    assert bar["roi"][1] >= 0.85, f"底栏搜索区过高: {bar['roi']}"


def test_hall_idle_wakes_showcase_with_a_blank_click() -> None:
    """展示态唤醒要有正证据：比赛按钮在 **且** 广告卡 CTA 在，两条件同帧成立才点。

    只认比赛按钮时，正常大厅一旦底栏文字识别抖动就会被点空白；正证据把「点空白」变成
    有依据的动作，也让唤醒与大厅判据互斥——两者先后顺序不再承担正确性。
    """
    graph = _load(STARTUP)
    idle = graph["startup.hall.idle"]
    assert idle["recognition"]["type"] == "And"
    param = idle["recognition"]["param"]
    assert param["all_of"] == ["startup.spec.race_btn", "startup.spec.showcase_cta"]
    assert param["box_index"] == 0

    cta = graph["startup.spec.showcase_cta"]
    assert cta["attach"]["_anchor_only"] is True
    assert cta["action"]["type"] == "DoNothing"
    spec = cta["recognition"]["param"]["custom_recognition_param"]
    # 车、品牌、车介绍、镜头都随玩家选择变，只有这句卡片文案不变
    assert spec["expected"] == ["了解更多"]
    roi = spec["roi"]
    assert roi[0] < 0.05 and roi[2] < 0.2, f"广告卡 CTA 搜索区越出左上卡片带: {roi}"
    assert 0.25 <= roi[1] and roi[3] <= 0.5, f"广告卡 CTA 搜索区越出左上卡片带: {roi}"

    action = idle["action"]["param"]
    assert action["custom_action"] == "MaaRM_Input"
    x, y = action["custom_action_param"]["point"]
    # 点画面中上部空地：避开左上广告卡、右上货币栏、右下比赛按钮、底栏与角色
    assert 0.3 <= x <= 0.7 and 0.15 <= y <= 0.45, f"空白点不在安全区: {x}, {y}"
    # 点完回确认链重判，**不能直接指到终点锚点**：终点节点没有 next，一命中任务就结束，
    # 业务跑图会在「刚点掉动画、还没干活」时被判完成（2026-12-01 真机事故）。
    assert idle["next"] == ["startup.hall.confirm.1"]
    assert idle["next"] != ["startup.anchor.hall_race"]


def test_startup_gate_waits_and_timeout_covers_ocr() -> None:
    gate = _load(STARTUP)["startup.advance.gate"]
    assert gate["recognition"]["type"] == "DirectHit"
    # 节流窗口不是越长越好：未知页每轮还要付候选扫描（~600ms）与半屏 OCR（~500ms），
    # 1.2 秒间隔下 OCR 占空比约两成，仍远低于「每轮全速」那条烧 CPU 的线。
    assert gate["post_delay"] >= 1000, "节流窗口太短，OCR 会接近全速"
    assert gate["timeout"] >= 3000, "超时必须覆盖一次整帧/半屏 OCR 的耗时"


def test_manager_daily_unknown_page_advance_is_gated_and_narrow() -> None:
    """车队经理也要有未知页推进兜底，但词表必须收窄；赛季结算页另有页面锚点。

    2026-12-10 真机：赛季切换把「新版本开启 → S1.4 最终段位 → S1.5 段位继承」压进
    竞技场流程。最终段位页的按钮是右下角「继续」，段位继承页改叫「进入新版本」——
    按钮文案每赛季都换，只按文案扩白名单就是打地鼠。这里锁两层：

    1. 赛季结算页认「页面」：左上徽标「最终段位 / 段位继承」当正证据，按钮由 And
       的第二个子识别交框，文案从推进词表来（含「进入」），换皮不影响；
    2. 其余未知页才轮到通用兜底，且词表不含「领取」（本模块边界是不领任何奖励）
       与「下一步」（结算页去向由专属节点决定）。
    """
    graph = _load(MANAGER_DAILY)
    nxt = graph["manager_daily.boot"]["next"]
    assert nxt[-1] == "manager_daily.advance.gate"
    # 赛季浮层会盖在选对手页上：必须先于终点判定与「挑战」出手，否则页面后面的
    # 元素一旦被读到就提前收段或误点。
    assert nxt.index("manager_daily.赛季切换推进") < nxt.index("manager_daily.挑战")
    assert nxt.index("manager_daily.赛季切换推进") < nxt.index("manager_daily.选对手就绪")
    assert nxt.index("manager_daily.赛季切换推进") < nxt.index("manager_daily.advance.gate")
    assert "manager_daily.advance" not in nxt, "未知页 OCR 不能直接挂在汇聚节点每轮候选里"

    season = graph["manager_daily.赛季切换推进"]
    assert season["recognition"]["type"] == "And"
    assert season["recognition"]["param"]["all_of"] == [
        "manager_daily.spec.season_settle_title",
        "manager_daily.spec.season_settle_cta"]
    assert season["recognition"]["param"]["box_index"] == 1
    title = graph["manager_daily.spec.season_settle_title"]["recognition"]["param"]
    assert title["custom_recognition"] == "MaaRM_Ocr"
    assert title["custom_recognition_param"]["expected"] == ["最终段位", "段位继承"]
    cta = graph["manager_daily.spec.season_settle_cta"]["recognition"]["param"]
    assert cta["custom_recognition"] == "MaaRM_Advance"
    assert cta["custom_recognition_param"]["zone"][1] >= 0.45
    # 赛季页若同时挂「领取奖励」，CTA 文案读不出时绝不能退化成点领取。
    assert "领取" not in cta["custom_recognition_param"]["words"]

    # 竞技场页锚点不能押在「高手竞技场」上：前缀的「高手」疑似联赛名，12-09 与 12-10
    # 只覆盖了高手联赛内部（3→4 级）和赛季模式改名（常规赛→冲刺赛）。改用右下功能栏
    # 四个通用标签——两季真机都能读到，且赛季浮层出现时整栏被压暗、读不到，不会误判。
    arena = graph["manager_daily.spec.arena_main"]["recognition"]["param"]
    arena_expected = arena["custom_recognition_param"]["expected"]
    assert "竞技场商店" in arena_expected and "战斗记录" in arena_expected
    assert arena["custom_recognition_param"]["roi"][1] >= 0.75, "锚点应落在底部功能栏"
    entry = graph["manager_daily.竞技场入口"]["recognition"]["param"]
    assert entry["custom_recognition_param"]["expected"] == ["竞技场"], \
        "入口卡片不能只认「高手竞技场」，前缀可能随联赛改名"

    gate = graph["manager_daily.advance.gate"]
    assert gate["next"] == ["manager_daily.advance", "manager_daily.boot"]
    assert gate["on_error"] == ["manager_daily.boot"]
    assert gate["post_delay"] >= 1000, "节流窗口太短，OCR 会接近全速"
    assert gate["timeout"] >= 3000, "超时必须覆盖一次半屏 OCR 的耗时"

    advance = graph["manager_daily.advance"]
    assert advance["recognition"]["param"]["custom_recognition"] == "MaaRM_Advance"
    param = advance["recognition"]["param"]["custom_recognition_param"]
    assert param["words"] == ["继续", "进入新赛季"]
    assert "领取" not in param["words"] and "下一步" not in param["words"]
    assert param["zone"][1] >= 0.45, "推进搜索区必须留在下半屏，避开顶部 HUD"
    assert advance["action"]["param"]["custom_action"] == "MaaRM_Click"
    assert advance["next"] == ["manager_daily.boot"]


def _freeze_ms(node: dict) -> int:
    value = node.get("pre_wait_freezes", 0)
    return int(value.get("time", 0)) if isinstance(value, dict) else int(value)


def test_step_confirm_anchors_require_consecutive_hits() -> None:
    graph = _load(INFINITE)
    for name in STEP_CONFIRMS:
        assert _freeze_ms(graph[name]) > 0, f"{name} 缺连续命中窗口"
        value = graph[name]["pre_wait_freezes"]
        if isinstance(value, dict):
            assert value.get("timeout", 0) > 0, f"{name} 的等待窗口没有总上限"


def test_poll_only_anchor_stays_fast() -> None:
    """事件介绍是等待循环里的驱赶触发，逐拍轮询，不加窗口拖慢循环。"""
    graph = _load(INFINITE)
    assert "pre_wait_freezes" not in graph["infinite_drive.__confirm.事件介绍"]
