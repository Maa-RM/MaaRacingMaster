# -*- coding: utf-8 -*-
"""车队经理侧每日任务表（手动维护的领域数据）。

任务文案与目标次数是游戏事实，放数据文件，不写进代码字面量。服务端任务
轮换或策划调整时只改 ``resources/data/manager_daily_tasks.json``。

``required_for_v1`` 表示 v1 是否以它作为完成目标；8 场任务与 3 场任务同
计数器，宝箱只需 6 个完成任务，故 8 场标 false、不追。
"""

from __future__ import annotations

import json
from functools import lru_cache

from . import RES_DIR

DATA_FILE = RES_DIR / "data" / "manager_daily_tasks.json"


@lru_cache(maxsize=1)
def load_task_table() -> dict:
    """读取并缓存任务表；文件缺失/损坏时抛错，启动前由 REQUIRED_ASSETS 拦截。"""
    with DATA_FILE.open(encoding="utf-8") as f:
        return json.load(f)


def v1_task_keys() -> tuple[str, ...]:
    """v1 需要关注的经理侧任务键（不含可跳过的 8 场任务）。"""
    return tuple(
        t["key"] for t in load_task_table()["tasks"] if t.get("required_for_v1")
    )
