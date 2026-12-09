# -*- coding: utf-8 -*-
"""每日奖励领取（daily_claim）插件包。

插件自包含契约：代码、pipeline、屏幕标定全部位于本目录内，
core/registry 按 manifest.py 自动发现；整个目录拷走即卸载、放入即安装。

模块边界：不切游戏模式、不做每日任务，只领赛季合约每日任务页上的
任务奖励和 210 钻宝箱；赛车大厅与车队经理大厅两条入口都支持。
"""

from pathlib import Path

# 插件根目录（plugins/daily_claim/）
PLUGIN_DIR = Path(__file__).resolve().parent
# 插件专属资源根（image/ + pipeline/ 均在其中）
RES_DIR = PLUGIN_DIR / "resources"
# 导航真源（节点图）与模板图目录
PIPELINE_DIR = RES_DIR / "pipeline"
IMAGE_DIR = RES_DIR / "image"
