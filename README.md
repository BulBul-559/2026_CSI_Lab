# CSI Lab · CSI 与 IQ 采集工作台

使用 ESP32-S31 和两块 ESP32-C5 在静态场景中采集 CSI。PC-A 运行 Hub，PC-A 和 MiniHost 上的 Agent 接入本机板卡。电脑和手机浏览器共用工作台，可以实时观测、按站录制、整组复核、发布和回读 H5。

[文档索引](docs/README.md) · [目录迁移清单](docs/design/目录迁移清单.md) · [离线重构验收](docs/design/离线重构验收记录.md) · [历史阶段验收](docs/v1.0.0/11-推进记录.md)

## v0.12.0-alpha.1 · IQ 开发版

现场采集请使用 `main` 的稳定标签 `v0.11.0`。本分支 `develop/iq` 用于隔离联测。网页右上角的个人面板显示工作台版本、网页构建时间、构建所用的 Git 提交、Hub 版本和数据库结构。缺少提交信息时显示“未记录”。

| 发布线 | 工作台、Hub、Agent | SQLite | 用途 |
| --- | --- | --- | --- |
| `main` | `v0.11.0` | 17 | CSI 实采、健康检查、联合补采 |
| `develop/iq` | `v0.12.0-alpha.1` | 22 | IQ 计划、短窗采集、观测、队列和回放的开发验证 |

**请勿将开发版指向现场数据目录。** 首次打开旧库会执行迁移 018–022。用独立目录验证，回退时使用稳定版及其结构 17 的原库或备份。更换程序不能逆转迁移。固件版本单独管理，双槽实验使用专用镜像，未随源码包分发板端密钥或实测数据。

安装依赖并构建网页后，可用以下命令在独立端口启动本机开发版。默认不接管板卡。

```powershell
& .venv/Scripts/python.exe -m csi_lab --root tmp/iq-alpha-data --port 8797
```

打开 [开发工作台](http://127.0.0.1:8797/)。实际设备接入见[IQ 台架手册](docs/operations/IQ有线验证.md)。多板同步、独立供电无线回读及 S31 连续流尚未完成验收。详见[开发总览](docs/design/IQ-00-开发总览.md)和[实测台账](docs/design/IQ-07-开发阶段与验收台账.md)。

## CSI 稳定版 v0.11.0

| 组件 | 当前约定 |
| --- | --- |
| 工作台、Hub、Agent | 同步使用 0.11.0，PC-A 集中存储，MiniHost 运行 Agent |
| 板卡 | 固件 0.5.0，仅支持 RANGE v3。旧协议或混版须先升级，历史档案仍可回读 |
| 数据 | SQLite 结构 17，实采 H5 格式 1.0.0。升级前[离线备份](docs/operations/开发与验证.md#离线备份和恢复)，旧 Hub 无法直接打开已迁移的库 |
| 规划 | Job 指定下行、上行或双向，Task 固定一个 BS。旧 T/R 点按 BS/UE 解释，旧记录保留下行语义 |

稳定版新增[静态采集健康检查与联合补采](docs/design/静态采集健康检查与联合补采.md)。历史报告可按需重新质检，原审核保留。集中复核可连续补采本站拒收组，逐组审核仍可用。从 v0.10.0 升级不涉及数据库结构迁移或板卡固件更新。

采集按 Project → Job → Task → Package → Item 组织。一次双路下行录制生成一个 Package、两个 Item。两个 UE 分时上行生成两个 Package，各含一个 Item。双路按发射序号和时间戳选取最早满足目标的完整配对，额外实收帧保存在 PC-A。同包配对不保证射频相位相干。

| 操作 | 入口 |
| --- | --- |
| 初次安装、升级、回退 | [开发与验证](docs/operations/开发与验证.md) · [结构 16 升至 17](docs/operations/v0.10.0上下行与现场引导.md#升级) |
| 换网、手机扫码、MiniHost 无线桥接 | [局域网换址](docs/operations/局域网换址.md) |
| 布点、切换方向、联合采集、复核与补采 | [BS 与 UE 操作](docs/operations/v0.10.0上下行与现场引导.md) · [现场与覆盖](docs/operations/现场采集与管理.md#现场与覆盖) |
| 查看记录、回收或恢复整组 | [数据中心](docs/operations/现场采集与管理.md#数据中心) |
| 核对模板，预览、发布及回读 | [H5 数据集与后处理](docs/design/H5数据集与后处理.md) · [C5 双向固定相位模板](docs/research/C5双向固定相位模板.md) |

## CSI 稳定版快速启动

以下现场命令在独立的 `v0.11.0` 目录中执行。

首次安装请按 [启动与节点接入](docs/operations/开发与验证.md) 配置 Python 3.13、Node.js 22 和网页构建。

**无板卡开发**可在独立目录按[离线验证](docs/operations/开发与验证.md#自动验证)运行模拟采集、回放、H5 发布回读和升级回退演练。测试不需要启动日常服务或连接 MiniHost。正式交付请从同一提交[构建并核验三份包](docs/operations/开发与验证.md#核对发布源码)。

**日常启动** 在 PC-A 双击 [Start-CSI-Lab.cmd](Start-CSI-Lab.cmd)，启动 Hub 和本机 Agent，随后在默认浏览器打开工作台。已有同版本 Hub 正常运行时只打开网页。启动失败时窗口会保留错误提示。

**已部署的双机实验室**在 PC-A 项目根目录运行 `.\Start-Lab.ps1 -Preview` 查看配置。确认已备份、服务尚未启动且位于可信测试网后，运行 `.\Start-Lab.ps1`，同时启动 Hub、本机 Agent 和手机 HTTPS 入口。MiniHost 的 Agent 随系统启动。两台主机空闲时均自动识别已登记板卡，换 USB 口或在两台电脑间移动板卡无需指定 A、B。换网后在本机管理页查看手机二维码、选择局域网网卡，详见[局域网换址和双机重连](docs/operations/局域网换址.md)。节点更新见[节点升级和回退](docs/operations/开发与验证.md#同步-pc-a-与-minihost-的节点程序)。

**仅本机建档和规划**可单独启动 Hub。

```powershell
& .venv/Scripts/python.exe -m csi_lab --root lab-data --port 8790
```

打开 [本机工作台](http://127.0.0.1:8790/) 即可建档和规划。默认使用免登录测试模式，网页与采集节点均无需输入配对码。实板操作还要启用节点 HTTPS 入口并启动各 PC 的采集进程。请勿同时运行[旧实验台](docs/archive/归档-早期工具与固件.md)。

**仅在可信测试网络使用免登录模式。** 网页默认仅监听本机。另开网页 HTTPS 入口后，能访问该地址的设备可直接查看数据和控制采集。能访问节点入口的设备可自行登记。需要恢复引导码和配对时，在 Hub 启动命令后加 `--require-auth`，详见[接入说明](docs/operations/开发与验证.md)。

仅查看已有 H5 时，完成依赖安装和网页构建后，单独运行 `& .venv/Scripts/python.exe -m csi_lab.views --port 8793`，访问[离线查看器](http://127.0.0.1:8793/viewer)。原始记录、模型、样例 H5、板端密钥和节点凭据均保留在本机。

## 固件编译

先阅读[固件与回传检查](docs/operations/开发与验证.md#固件与回传检查)。以下命令只编译固件。在 ESP-IDF v6.1 PowerShell 中分别生成不同的配置文件，保留各自的构建目录。默认构建启用 `CSI_MULTI`。现有实验室升级前请先恢复本机的 `main/lab_keys.h` 和 `main/ether_key.h`，缺失时构建会生成新密钥。三块板必须使用同一套密钥。

```powershell
$env:IDF_TARGET='esp32s31'
idf.py -B build-s31 -D "SDKCONFIG=$PWD/sdkconfig.s31" build
$env:IDF_TARGET='esp32c5'
idf.py -B build-c5 -D "SDKCONFIG=$PWD/sdkconfig.c5" build
```

[早期工具与刷写备份说明](docs/archive/归档-早期工具与固件.md) · [v1.0.0 推进计划](docs/v1.0.0/README.md)
