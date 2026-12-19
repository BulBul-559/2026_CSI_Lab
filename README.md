# CSI Lab · 分布式 CSI 实验台

使用 ESP32-S31 和两块 ESP32-C5 进行同包采集。支持 USB-UART、S31 网口直连、ESP-NOW 无线控制与片上缓存回传。网页提供设备状态、实时频响、CIR、PDP、测点录制和回放。

## CSI Lab v0.1.0

PC-A 统一管理场景、任务、原始 CSI 和发布版本。通过浏览器规划点位、观测波形、逐站录制和整组复核，按需要选样并发布 H5。采集按 Project → Job → Task → Package → Item 组织。一次双路录制产生一个 Package、两个 Item，各路保留完整实收记录。

首次安装请按 [启动与节点接入](docs/开发与验证.md) 配置 Python 3.13、Node.js 22 和网页构建。已有环境从项目根目录启动。

```powershell
& .venv/Scripts/python.exe -m csi_lab --root lab-data --port 8790
```

打开 [本机工作台](http://127.0.0.1:8790/) 即可建档和规划。默认使用免登录测试模式，网页与采集节点均无需输入配对码。实板操作还要启用节点 HTTPS 入口并启动各 PC 的采集进程。不要同时运行下方旧程序。

**仅在可信测试网络使用免登录模式。** 网页默认仅监听本机。另开网页 HTTPS 入口后，能访问该地址的设备可直接查看数据和控制采集。能访问节点入口的设备可自行登记。需要恢复引导码和配对时，在 Hub 启动命令后加 `--require-auth`，详见[接入说明](docs/开发与验证.md)。

仅查看已导出的 H5 可单独运行 `& .venv/Scripts/python.exe -m csi_lab.views --port 8793`，访问 [离线查看器](http://127.0.0.1:8793/viewer)。本机样例和实板覆盖范围见 [v0.1.0 验收记录](docs/v0.1.0验收.md)。设计基线见 [系统总体架构](docs/系统总体架构设计.md)。

## 旧版 station.py 实验台

在项目根目录运行以下 PowerShell 命令。双机连接、固件密钥及设备接线见 [实验台使用说明](STATION.md)。

```powershell
python -m venv .venv
& .venv/Scripts/python.exe -m pip install -r requirements.txt
& .venv/Scripts/python.exe station.py --name PC-A
```

打开 [实验台](http://127.0.0.1:8780/)。双机模式启动脚本用 `-HubIP` 指定主机地址，也可将地址写入本地 `hub-ip.txt`。实验数据、配对凭据和板端密钥保存在本地。已有设备重新编译时请沿用原密钥。

## 旧版单机实验与固件

请用 `multi_view.py` 和 [本机实验台](http://127.0.0.1:8770/)。见 [模式、测试结果与恢复说明](MODES.md)。下文的 8768 页面、原采集脚本适用旧版 DCS1 固件。

使用 ESP-IDF v6.1，信道 11（2462 MHz），带宽 20 MHz，ESP-NOW 广播。无需建立 AP 连接。

| 角色 | 端口 | 接口 | MAC |
|---|---|---|---|
| S31 TX | COM8 | USB-UART 115200 | 1c:29:04:d1:fe:b0 |
| C5 RX1 板载 | COM6 | 原生 USB Serial/JTAG | 10:bd:a3:df:2d:8c |
| C5 RX2 外置 | COM9 | USB-UART 4000000 | 10:bd:a3:f3:c1:28 |

两块 C5 共用同一固件。更换 S31 或板载天线 C5 时，请更新 main/rx.c 中的 sender 或 native_board。更换端口时使用 --tx、--rx1、--rx2。旧单路网页请保持暂停。

## 运行

在本目录打开 PowerShell，使用之前的 Python 环境（依赖 numpy、pyserial）。

```powershell
& .venv/Scripts/python.exe viewer.py
```

访问 [双路瀑布图](http://127.0.0.1:8768/)。网页请求维持发射，暂停会停止发射并释放串口，关闭所有页面约 6 秒后也会停止。若 PC 异常中断，发射端最后一次启动命令 10 秒后到期。

暂停网页并等待串口释放后可独立测试。文件名请自行选择，避免覆盖旧结果。

```powershell
& .venv/Scripts/python.exe radio.py --rate 24 --period 500 --seconds 30 --report runs/retest.json
& .venv/Scripts/python.exe -m unittest -v
```

## 数据含义

- 默认 48 字节、24 Mbps、定时周期 500 µs。上一包仍在发送时跳过本次触发。发射序号只在 esp_now_send 接受后递增。发射时间戳取调用前的微秒计时，实际空口发送可能更晚。
- 接收端检查源 MAC、信道和报文标识，将发射序号、发射时间戳、接收时间戳、板端丢弃计数、RSSI、无效标记和 53 个 L-LTF 复数槽封装为带 CRC32 的 132 字节记录。中心槽不显示。仅看同包按发射序号和发射时间戳的交集绘图，各列包数包含未配对记录。
- 两列共用发射时间轴，近 2 秒按 10 ms 聚合。相对幅度减去各包的子载波幅度中位数（dB），再取均值。相位对齐逐路参考各自首包，去斜率对每包沿频率拟合一次项。相位对齐开启时按时间行取复数均值并对相位曲线居中，关闭时取末包的主值相位或 I/Q。自动色标在相位对齐时按两路相位绝对值的 P98 计算。两路没有共享本振，不能据此直接测量绝对相位差。
- runs/dual-30s.json 记录了首次 30 秒验证。配对比例以 S31 接受的发包数为分母。网页保留滚动窗口，没有长期保存原始 CSI。

## 编译

在 ESP-IDF v6.1 PowerShell 中分别生成不同的配置文件，保留各自的构建目录。

```powershell
$env:IDF_TARGET='esp32s31'
idf.py -B build-s31 -D "SDKCONFIG=$PWD/sdkconfig.s31" build
$env:IDF_TARGET='esp32c5'
idf.py -B build-c5 -D "SDKCONFIG=$PWD/sdkconfig.c5" build
```

刷写前的 runs/before-COM6.bin、before-COM8.bin 和 before-COM9.bin 各包含原板从偏移 0 起的 0x110000 字节，覆盖本次烧录区域。它们只用于各自原板的恢复，非全盘镜像。SHA256 记录保存在同目录。
