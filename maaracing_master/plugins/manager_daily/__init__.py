# -*- coding: utf-8 -*-
"""车队经理日常（manager_daily）插件包。

插件自包含契约：代码、pipeline、屏幕标定全部位于本目录内，
core/registry 按 manifest.py 自动发现；整个目录拷走即卸载、放入即安装。

模块边界：只做车队经理模式的每日小任务，不领 210 宝箱；210 宝箱与
每日任务奖励由同队列里的 daily_claim 模块领取。
"""

from pathlib import Path

# 插件根目录（plugins/manager_daily/）
PLUGIN_DIR = Path(__file__).resolve().parent
# 插件专属资源根（image/ + pipeline/ 均在其中）
RES_DIR = PLUGIN_DIR / "resources"
# 导航真源（节点图）与模板图目录
PIPELINE_DIR = RES_DIR / "pipeline"
IMAGE_DIR = RES_DIR / "image"
