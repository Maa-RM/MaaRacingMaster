# -*- coding: utf-8 -*-
"""车队经理日常插件清单：供 core/registry 自动扫描发现与注册。

契约：ID 唯一标识；MODULE_CLASS 定位模块类（plugins/<id>/<path>.py 的 <attr> 类）。
NAME / STAGE_ORDER / REQUIRES / REQUIRED_ASSETS 从模块类读取（单一来源）。
"""

ID = "manager_daily"
MODULE_CLASS = "module.ManagerDailyModule"
