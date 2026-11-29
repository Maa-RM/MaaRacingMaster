<p align="center">
  <img src="assets/maarm_icon.png" width="140" alt="MaaRacingMaster logo">
</p>

<h1 align="center">MaaRacingMaster</h1>

<p align="center">
  <em>《巅峰极速》的自动化小助手 —— 图像识别 + 模拟输入，把比赛交给程序跑。</em><br>
  <sub>由 <a href="https://github.com/MaaXYZ/MaaFramework">MaaFramework</a> 驱动</sub>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.11-blue?logo=python" alt="Python">
  <img src="https://img.shields.io/badge/框架-MaaFramework-informational" alt="MaaFramework">
  <img src="https://img.shields.io/badge/platform-Windows-blue" alt="Platform">
  <img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License">
  <img src="https://github.com/Maa-RM/MaaRacingMaster/actions/workflows/test.yml/badge.svg" alt="Test">
  <a href="https://afdian.com/a/MaaRacingMaster">
    <img src="https://img.shields.io/badge/爱发电-赞助-blue?logo=afdian&logoColor=white" alt="爱发电 赞助">
  </a>
</p>

<p align="center">
  <a href="https://github.com/Maa-RM/MaaRacingMaster/releases">下载</a> ·
  <a href="docs/CODE_WIKI.md">文档</a> ·
  <a href="https://github.com/Maa-RM/MaaRacingMaster/issues">反馈</a>
</p>

***

> [!IMPORTANT]
> **QQ 群 1107746118**
>
> 项目目前仅单人业余维护，开发和测试都缺人手。用着出错、想报 bug、想提需求，或者想一起写插件、改代码、帮忙测新版本，都可以进群——用户和开发者都欢迎。提 Issue 也行，群里通常更快。

## 能做什么

- 自动跑「极速狂飙」，可循环连刷
- 自动跑「车队经营」，每天自动收菜
- 任务卡编排：多个任务顺序执行，可从任意阶段起步
- PEEP 实时预览程序行为，游戏后台挂机运行
- 插件化：一个活动 = 一个自包含目录，复制即装、删除即卸

## 截图

| 主控 | 数据 |
| --- | --- |
| ![主控](https://github.com/user-attachments/assets/1dc8f190-05f0-4ba6-9783-e731b7f9dc6d) | ![数据](https://github.com/user-attachments/assets/b6ba3c9e-c78f-4609-a98a-b72fb60542a2) |

| 设置 | 关于 |
| --- | --- |
| ![设置](https://github.com/user-attachments/assets/0ff5e2c6-738a-41b7-a956-dbea28d8a0cb) | ![关于](https://github.com/user-attachments/assets/4e653c30-5739-4d8d-a3f1-ca50c3a4d499) |

## 下载与运行

1. 在 [Releases](https://github.com/Maa-RM/MaaRacingMaster/releases)（或 [CNB 镜像](https://cnb.cool/MaaRacingMaster/MAIN/-/releases)）下载最新 zip，解压到任意目录。
2. 双击根目录的 `MaaRacingMaster.exe`，启动时会请求管理员权限。
3. 需要模型时，在插件面板点「一键安装模型」，完成后无需重启。

> **从旧版升级**：新包解到新的空目录，确认能读到原有配置与模型后再删旧目录。用户数据在 `%APPDATA%\MaaRacingMaster`（更早的版本是 `MaaRacingAssistant`，升级前改名即可）。

## 环境要求

- Windows 10/11 64-bit，管理员权限
- 游戏窗口 1280×720
- 模拟输入需要 [ViGEmBus](https://github.com/nefarius/ViGEmBus/releases) 虚拟手柄驱动
- 可选：NVIDIA / AMD 独立显卡（DirectML 加速）

## 从源码运行

```powershell
git clone https://github.com/Maa-RM/MaaRacingMaster.git
cd MaaRacingMaster
py -3.11 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
.\dev-shell.cmd
```

`dev-shell.cmd` 会按需编译 WinUI 3 壳并启动；改 Python / pipeline 存盘即生效，不用重新打包。详细步骤与排错见 [docs/SELF_CHECK.md](docs/SELF_CHECK.md)。

## 插件

活动能力全部来自插件：一个活动一个自包含目录，放进 `maaracing_master/plugins/` 即被扫描注册，删掉即消失，core 不需要改。插件只能经 `capture` / `gamepad` / `debug_renderer` 等窄接口与宿主交互，拿不到高权限对象；虚拟手柄与渲染器的生命周期由宿主托管。开发从 [templates/plugin/](templates/plugin/README.md) 复制起步。

## 反馈

- 遇到问题请提 [Issue](https://github.com/Maa-RM/MaaRacingMaster/issues)，或到上面的 QQ 群问。个人业余项目，不保证响应时限。
- 欢迎大佬们 fork 与 PR，流程见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 声明

本软件免费开源，仅供学习交流，请勿用于代练、外挂、刷榜等商业或破坏平衡的用途。程序只做画面识别与模拟输入：不读取或修改游戏数据、不注入进程、不改游戏文件、不抓包。用自动化操作游戏账号存在违反用户协议的风险，后果自负，与项目及开发者无关。

## 赞助

如果这个项目对你有帮助，欢迎[在爱发电上赞助](https://afdian.com/a/MaaRacingMaster)。

## 许可证

源码 [Apache-2.0](LICENSE) © ZRY，非营利开源项目，不提供商业授权。模型权重按文件边界沿用上游许可（物品感知为 AGPL-3.0 衍生，线观测按 BDD100K 非商业/科研），主包不含权重；运行依赖各自保留其许可证（含 LGPL-3.0 的 MaaFramework）。详见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) 与[资源包说明](maaracing_master/plugins/infinite_drive/resources/models/README.md)。

游戏名称与商标归开发者与发行方所有；识别模板取自游戏界面截图，只作本机匹配用，不对其主张权利。

## 项目统计

<p align="center">
  <a href="https://star-history.com/#Maa-RM/MaaRacingMaster&Timeline">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=Maa-RM/MaaRacingMaster&type=Timeline&theme=dark" />
      <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=Maa-RM/MaaRacingMaster&type=Timeline" />
      <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=Maa-RM/MaaRacingMaster&type=Timeline" width="75%" />
    </picture>
  </a>
</p>

<p align="center">
  <a href="https://github.com/Maa-RM/MaaRacingMaster/stargazers"><img src="https://img.shields.io/github/stars/Maa-RM/MaaRacingMaster?style=for-the-badge&logo=github" alt="GitHub Stars"></a>
  <a href="https://github.com/Maa-RM/MaaRacingMaster/forks"><img src="https://img.shields.io/github/forks/Maa-RM/MaaRacingMaster?style=for-the-badge&logo=github" alt="Forks"></a>
  <a href="https://github.com/Maa-RM/MaaRacingMaster/graphs/contributors"><img src="https://img.shields.io/github/contributors/Maa-RM/MaaRacingMaster?style=for-the-badge&logo=github" alt="Contributors"></a>
  <a href="https://github.com/Maa-RM/MaaRacingMaster/blob/master/LICENSE"><img src="https://img.shields.io/github/license/Maa-RM/MaaRacingMaster?style=for-the-badge&logo=apache" alt="License"></a>
</p>

<p align="center">
  <a href="https://github.com/Maa-RM/MaaRacingMaster/graphs/contributors">
    <img src="https://contrib.rocks/image?repo=Maa-RM/MaaRacingMaster" alt="Contributors">
  </a>
</p>
