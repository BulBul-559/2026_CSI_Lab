# IQ 有线台架

[验收台账](../design/IQ-07-开发阶段与验收台账.md) · [信号与质量](../design/IQ-06-数据格式与质量验收.md) · [回到索引](../README.md)

## 接线与隔离

每块板只需一根 USB-UART 数据线完成安装、换槽、命令和原始段回读。S31 的网线用于 CSI 直连。实验台按桥片序列号和芯片 MAC 双重绑定，COM 号只作本次定位。以下是本轮读取的硬件条件。

| 板型 | 芯片修订 | Flash | CSI 串口 | IQ 串口 | 本轮接线 |
| --- | --- | --- | --- | --- | --- |
| C5 A | 1.2 | 32 MiB | 4 Mbaud | 4 Mbaud | COM13 |
| C5 B | 1.2 | 32 MiB | 4 Mbaud | 4 Mbaud | COM9 |
| S31 | 0.0 | 16 MiB | 921600 baud | 2 Mbaud | COM8，RJ45 |

C5 的 179,456 对 IQ8 样本约占 8.9728 ms，358,912 字节。按 8N1，4 Mbaud 理想回读下限约 0.90 s。S31 同样长度约 1.79 s，8,257,536 对样本约 82.58 s。采样、回传和下一轮的间隙分开计量。S31 大段依赖运行时最大连续 PSRAM 块，以 IQ 的 INFO 和完整回读为准。

先在空目录或库副本启动开发版。CLI 维护和刷机期间停用占用设备的 Hub、Agent 和串口助手，确认没有正在执行的任务、待回读的缓存或轮次。CSI 与 IQ 的校准、审核及 H5 互相独立。历史 IQ8 仅需在观测页选择 I/Q 顺序、采样率与中心频率，提供已知 CRC 可核对来源。未知的分量顺序及全程射频静默均保持未验证。

## 从隔离目录构建

以下命令从 CSI_Lab 目录运行。构建、检查和安装使用已激活的 ESP-IDF v6.1 环境，Hub、离线样本与台架测量使用项目 Python。保留两套原始工程，校验输入指纹后在临时工作树应用覆盖层。CSI 构建需要本机已有的两份控制密钥头文件。受信环境外不要复制 CSI 镜像、密钥、NVS 或编译中间目录。

```powershell
python -m tools.acceptance.iq_build seal
python -m tools.acceptance.iq_dual_build --target c5
python -m tools.acceptance.iq_dual_build --target s31
.venv\Scripts\python.exe -m tools.acceptance.iq_samples
```

构建报告写入 `output/iq-dual`。逐目标检查两份报告的 IDF 版本、槽号、分区摘要、共用控制代码及各应用 ELF 摘要。记录报告的 work 值，以 `tmp/<work>` 作为相应输入路径。**禁止使用单个 IQ 工程生成的默认 flash_args**，它会把应用写到第一个槽。

## 安装与恢复

运行 `python -m tools.acceptance.iq_install <CSI工作目录> <IQ工作目录> --port <COM号> --serial <桥片序列号> --mac <12位小写MAC>` 做纯离线核对。确认本次目标、供电与原 CSI 均正常，现场维护时才加 `--install`。仅在首次迁移确认可清理旧 model 的这块 S31 时加 `--clear-model`。该操作会擦除其 0x200000 至 0x1000000（右端不含）的旧 model 数据，无法从重刷 CSI 恢复该模型。开发台未保留整片 Flash 副本。

工具按板逐一检查原 CSI 空闲状态、身份、ROM、容量、安全状态和分区表，保留原 0x9000 至 0x10000 的 NVS 与 PHY 数据并比对摘要。安装 CSI 到 0x10000，IQ 到 0x210000，otadata 到 0x410000，独立控制区在 0x412000。两槽共用 CSI 启动器。首次启动显式选中已确认的 CSI 槽，核对 INFO 和 MINFO 后才能执行换槽。操作过程中不要断电。

- 换槽时新应用必须在 30 s 内经原物理路径确认。通信超时先核对当前启动实例与两槽摘要，不重复写入提交命令。未确认的应用可在有有效旧槽时重启回退。
- 写入时断电、两槽均无法启动或无法读取身份时停止自动处理。隔离该板，使用 UART 下载模式及登记的同板型原 CSI 发布构建恢复启动器、配套分区表和 CSI 应用，再检查 INFO、身份、RANGE、空闲状态。不要将另一板型的启动器混用，不要清空 NVS。
- 旧部署使用的 C5 和 S31 应用 ELF 前缀分别为 `bc2abd0ada3e0b39` 和 `5d02f488e4e0139f`。本机可定位到 `build-c5-cache1024` 与 `build-s31-v020`。后者的配套表为单 factory 槽，和实板旧 model 表不同。恢复应用不代表恢复原分区数据。

### 后续更新与原现场程序

仅更换接收算法可在安装命令中指定 `--iq-only --install`。这要求双槽板运行已确认且空闲的同一 CSI 构建，分区表和启动器与配对构建一致。工具只写 0x210000 的非活动 IQ 应用，回读后核对启动选择、控制区、NVS、PHY 及重启后的两槽身份。不能与 `--clear-model` 同用。

在原结构 17 的 Hub 上采 CSI 时，原程序仍要求固件 0.5.0。该台架提供固定清单回退工具，指向常规双槽构建目录和原始 v0.5.0 镜像。先运行 `python -m tools.acceptance.iq_field_restore <常规CSI目录> <常规IQ目录> <原版csi_dual.bin> --port <COM号> --serial <序列号> --mac <板卡MAC>`。核对离线检查后，才用相同参数加 `--install` 逐板执行。仅接受本次封存的镜像摘要、已知双槽布局与空闲 CSI 0.6.0。该操作保留双槽启动器和分区表，恢复常规 IQ 备用镜像和原现场 CSI，默认进入 CSI。0.5.0 没有换槽命令，下一次联测需用 `iq_install` 安装相应双槽应用。不要把仅恢复现场 CSI 误记为交付了 IQ 功能。

### S31 特例与串口回读

本机 S31 使用 CP210x USB-UART，登记清单为这块板设置 `"iq_reset": "uart_rts"`。软件重启时实测出现过 `oct_psram: PSRAM chip is not connected`，在进入应用前回退。硬复位对照确认同一块板的 IQ 应用可访问 8,257,536 对样本的缓存。仅在 CSI 收到对应操作的完整 COMMIT 确认后才通过 RTS 脉冲复位，DTR 保持释放。普通探测、不确定应答、IQ 返回 CSI 和未登记的串口不触发脉冲。新接线先确认 RTS 对应 EN，其他设备默认保持软件重启。

Windows 端为高速 IQ 回读申请 1 MiB 接收缓冲。驱动可能忽略该请求。停止接收 5 秒或超过总时限就把已收到的字节留作诊断。即使板端报告正常，主机仍须核对完整长度、CRC 和原始文件回读摘要。未确认回读结束的板留在 IQ，核对同一启动实例和空闲状态后才允许单独返回 CSI。不重录填补缺失字节。

### S31 自主换槽诊断

本节只用于已经按上节恢复现场版的双槽 S31。两条试验路径都使用 `iq_reset="software"`，不从上位机拉动 RTS。原有 S31 镜像继续按各自验证过的接法使用。运行环境独占串口，按本机实际 USB 序列号、MAC 和 Hub 代次核对。安装前先运行同一条不带 `--install` 的命令。不得与清理旧布局或单刷 IQ 的参数合用。

| 用途 | 构建与安装选项 | 硬件边界 |
| --- | --- | --- |
| 只查启动 | `iq_dual_build --target s31 --s31-reset-bench`，安装追加 `--s31-reset-bench` | 两槽仅串口诊断，无 Wi-Fi、网口、采样或发射。IQ 槽保留外部内存初始化和启动自检 |
| 实际接收 | `iq_dual_build --target s31 --app csi --s31-core-reset`，安装追加 `--s31-core-reset` | 仅配已核对的普通 IQ 槽，CSI 关闭主动心跳。收到完整提交应答并排空串口后，板端执行系统复位。回 CSI 仍用原 IQ 应用的复位方式 |

诊断版使用 `python -m tools.acceptance.iq_s31_reset <CSI工作目录> <IQ工作目录> --binding <本机单板绑定文件> --epoch <代次> --out <新文件>`。默认只查启动状态。绑定文件只放安装工具输出的单个 JSON 对象，去掉报告路径等日志。核对 `stage=preflight` 和初始 CSI 启动标识后，在新输出路径追加 `--execute-from-boot <对应标识> --rounds 1`。每次最多三轮。核对每次两槽的新启动标识、确认应答、IQ 原始复位原因 3 和连续可用 PSRAM 至少 16,515,072 B。诊断槽不计入真实采样。异常停止时先查当前应用和回退情况，不能用后续成功的重试覆盖原记录。

实际接收版使用 `python -m tools.acceptance.iq_wired dual <私有登记清单> --reports <配对报告目录> --mac <实际身份> --epoch <代次> --preflight`。每个实验都需要新的初始启动标识和空输出路径。纯换槽时将预检选项替换为 `--execute <启动标识> --out <新目录> --switch-trials 20`。两次切换后各发起一次新的同目标事务，只允许查询，复核启动标识和应用均未改变。首个异常即停。单次接收则不带 `--switch-trials`，预检和执行都加 `--profile s31-iq8-20m-179456 --center-hz 2462000000 --order QI`。使用 `python -m tools.acceptance.iq_report <试验目录>` 复查各轮，分开报告纯换槽时间和含采集的时间。试验结束回到空闲 CSI 后再按原步骤恢复现场版。

普通实际接收版的 CSI 和 IQ 若分开构建，用 `python -m tools.acceptance.iq_dual_build --inspect <系统复位CSI工作目录> <普通IQ工作目录>` 一起核验，再使用 `output/iq-dual-s31-core` 的配对清单。纯换槽的实测统计和串口短读实例见[有线往返台账](../design/IQ-07-开发阶段与验收台账.md#2026-12-29有线双槽往返与普通短窗)。普通 REC 读回缺字节时无法判断缺失位置，保全原始字节并隔离整批。先确认接收已结束、当前板与原启动标识一致、两个镜像可信且空闲，再办理回程。不能用新采样替换原残段。

### 短时无线管理

用 `--mode-bench` 单独构建维护镜像。用同一台架的鉴权组分别登记专用有线桥和无线 C5。私有清单只保留一项 `devices` 并设 `bridge=true`，`wireless_controls` 只有一项，填写 `model`、`mac`、`via`（桥 MAC）、`csi_elf`、`iq_elf`。叶节点串口不在清单中，不能在无线失败时偷偷改用有线。维护镜像没有采样业务，不能交给常规 Agent。

经授权的 CH11 控制环境中运行 `python -m tools.acceptance.iq_bridge <私有绑定> --epoch <Hub代次> --mac <叶节点MAC> --preflight`。预检会发送无线查询。核实两板均处于空闲 CSI 后，将预检参数换为 `--execute <fingerprint> --out <新目录>`。检查桥启动实例不变、叶节点三次启动实例相异、两槽镜像和双向确认记录。此流程只证明管理链路，不能代替无线数据回传验收。

S31 分块回读、直连网口和独立 H5 核验见[回传台架](IQ回传台架.md)。

### 双板无线参考台架

仅在授权的 CH11 实验环境使用。单独构建 C5 的 `--sync-bench` 双槽，S31 使用 `--app csi --sync-bench` 和常规 IQ 槽。核对 `output/iq-dual-bench` 的两个 pair 清单。三板均以有线方式管理，S31 留在 CSI 发出一轮参考、A / V / B 标记及一至两个时隙的帧，两块 C5 必须处于新切入的 IQ 实例。接收器等待参考后以 50 ms 为目标延迟，保存回调时间和进入采样代码的代理时间。丢参考、超时或恢复失败单列。

从项目环境运行 `python -m tools.acceptance.iq_anchor <bindings.json> --tx <S31_MAC> --rx <A_MAC> <B_MAC> --epoch <当前Hub代次> --preflight`。不加预检或执行参数仅核对本地清单。仅在确定要发一轮时将预检参数换为 `--execute <预检摘要> --out <新目录>`。不会自动补发。使用 `python -m tools.acceptance.iq_events <新目录>` 复核回执和原始记录。仅有能量候选不能确认同一事件，须另提供可独立复核的逐路解码证据。未校准绝对时基或采样偏移时，不作样本同步结论。

预检输出绑定本次使用的 Hub 代次、计划和实际启动实例。换代、换板、重启或换槽后重新预检，旧版未绑定代次的摘要不能再用。操作人仍需核对真实 Hub 代次，摘要本身没有发现 Hub 的能力。接收板在发射前已经退出、断线或有异常回执时取消本轮。

回读时分别写入两路并强制落盘、复读比对。一路写入失败仍尝试保存另一路。若 `storage_confirmed=false`，本轮未完成，禁止导出。查看 `storage_error` 和 `recovery_deferred`，先保留供电、现场目录与可读数据，排查磁盘后人工核实设备并按有线恢复流程处理。短段不保证板端仍有副本。整盘不可写时可能只有预约文件，不能依此判定已恢复或允许重新发射。

### C5 发射、C5 与 S31 混合接收

这一路仅用于隔离开发，尚未通过混合实板验收。S31 需从 ESP-IDF v6.1 项目环境运行 `python -B -m tools.acceptance.iq_dual_build --target s31 --s31-rx-bench`，使用带接收能力的专用双槽组合。有线绑定的 `iq_reset` 必须为 `uart_rts`。常规快照、持续流、分块长段和只含同步发射的旧 S31 组合均不能替代。两块 C5 使用同一组优先暂存长窗镜像。

将两份已核验的 `c5-pair.json` 和 `s31-pair.json` 放在同一独立目录。以下命令只核对文件，不打开串口。必须先按实板身份核对接线、镜像和恢复路径，才可以进行下一次经授权的预检。

```powershell
python -m tools.acceptance.iq_anchor <私有绑定> --reports output/iq-mixed-callback --tx <发射C5> --rx <接收C5> <接收S31> --slots 2000 4500 --tx-origin reference_callback --rx-lead-us 100
```

计划中的 `rx_models` 顺序决定偏移量的正负方向。两路均固定为 2462 MHz、20 MSa/s、179456 对。C5 按 IQ8CHAIN 验证 25 步连续性，S31 按 DATA 验证 90 个 DMA 节点、179454 对计时跨度及积压。两路独立核对接收时间、字节和 CRC。解码证据分别约束各路的 IQ 或 QI 排列，同一路前后冲突即拒绝。相对拟合按各自的顺序解释，归档仍保留原始交错字节。

混合接收预检通过 `IREADY` 检查发射板的空闲状态、信道、带宽、协议、队列和温度。新计划还要求发射清单有 `@IPREPC`。接收板从收到参考的本地回调起等待 49900 µs。发射板从参考帧成功回调起等待 50000 µs 再加各时隙偏移。发端 `ITIME` 保持以参考提交为零点。任一阶段超时即停，不补发。回调并不代表接收端确认。早期未指定 `tx_origin` 的计划仍按提交时刻计算，不能把它的记录按新方式解释。

### 发送时延诊断

仅同步台架的 CSI 镜像可声明 `@ILAT`。第一批配对清单和四轮未通过时序检查的原始证据位于 `output/iq-dual-bench-latency`，见[第四轮台账](../design/IQ-07-开发阶段与验收台账.md#2026-12-29第四轮-pc-a-混合双收与逐帧时延)。换用候选时先核对两板型的镜像、端口与绑定，预检和单次执行都选同一份 `--reports` 目录。工具会把 `tx_latency=true` 绑定到本次计划摘要，旧摘要不能用于这次执行。

采集或超时退出后，只有在发端回到 `home` 且核对 CSI 身份后，工具才按时隙索引读取一次 `ILAT`，每次最多等待 350 ms。回执给出轮次、索引、发送函数入口、返回和回调时刻，单位为相对参考帧 R 提交的 µs。未发生的事件用 −1 表示。缺失、身份变化和格式不符均保留原始采样与失败证据，不重发。

`iq_anchor_report <目录> --details` 在原 `ITIME` 证据通过核对后列出 `tx_latency`。先看每帧的有效观测数和缺测数，再比较提交至入口、调用耗时、入口至回调和返回后等待。回调早于返回时单列次数，返回后等待留空。以上时刻都来自发射板的软件时钟，不能换算成天线发射时刻或传播时延。原超时门槛与失败分母保持不变。

若首次状态为 `failed … held`，在原有 2 秒期限内只读轮询 `ISTAT`，要求故障原因、任务轮号、提交与回调计数均未变化，且锁状态转为 `home` 才读取失败前缀。超时、隔离、状态跳变均中止读取。即使设备随后报告成功也不改判，不会自动重新触发。

已有私有解码结果时，可生成本地逐帧表与相邻帧间隔图。目标文件必须不存在，并位于采集和解码目录以外。下例使用第四轮台架结果，无需连接设备。每个 `--partial` 都会复查原件和对应解码回执，不按目录名猜测轮次。仅有 R 的记录无窗内帧，仍计入总数。

```powershell
$batch = 'output/iq-dual-bench-latency'
python -B -m tools.acceptance.iq_timing_view $batch --dual-ltf --partial "$batch/partial-02" --partial "$batch/partial-04" --write output/iq-latency-recheck.html
```

相邻间隔均以各设备自己的时钟计算，只有相邻两帧的回调与两路前导均可核实时才画图。发送调用耗时短而接收间隔同时变长，须排查空口前等待。不要用发送端回调时刻与接收端的绝对时间戳直接相减。

### 查看前导附近的接收功率

使用已绑定的原始段和解码回执，单独输出各接收机的相对功率统计。下面的例子只读第五轮的 4 次记录，不连接串口。

```powershell
$batch = 'output/iq-dual-bench-quiet'
python -B -m tools.acceptance.iq_air_activity $batch --dual-ltf --partial "$batch/partial-01" --partial "$batch/partial-02" --partial "$batch/partial-03"
```

每路每 8 µs 一格，分别去除 I 和 Q 的均值。排除本轮已解帧及两侧 16 µs、量程触边和恒定格。以其余格的功率 P10 加 6 dB 作该路的相对活动门限。可用参考格少于 64 个时不估计。比较 `before_preamble`（前导保护区前 256 µs）、`before_nominal`（名义时隙前 256 µs）和 `nominal_to_guard`（名义时隙到实际前导保护区）。每个比例都要看可用格数，没有可用区间时不要填零。接收增益、噪声和其他发射源都能改变此值。该诊断无法测出发射侧的信道忙闲或队列等待，不参与验收。

### 从计划导入双收台架

在隔离开发版的 IQ 主动测量 Job 中锁定至少一个 BS 和两个 UE 点。CH11 预设「S31 发 · 双 C5 收」默认使用原提交计时，接收提前 500 µs。要按参考帧回调计时，在「同步与控制」的「S31 发射计时」中选择回调，接收提前 100 µs。「C5 发 · C5 和 S31 收」仍自动使用回调计时。默认 D1 在 2000 µs，添加第二个时隙时 D2 在 4500 µs，同一发射板、同一 BS。预览和发布均不接触硬件。

S31 回调计划在发布请求中写入 `plan.sync.tx_origin=reference_callback`。仅支持有线单轮、回读后继续、两路各 179456 对、20 MS/s，S31 兼任参考和唯一发射板，每个时隙只发一帧 HE20。导出文件同时固定 `tx_model=S31`、`rx_models=["C5","C5"]`、`tx_origin=reference_callback` 和 `rx_lead_us=100`。核对发射镜像的 `@IPREPC` 和 `@IREADY` 能力。缺少能力时停止，禁止改用提交计时继续。旧计划保持原摘要。

三块板的物理身份必须在发布前登记。PC-A 本机管理员展开已发布记录后点「查看台架计划」，核对站次并点「导出台架计划」。一次导出对应一站一轮。文件中为计划点位，不能代替现场实测。更换设备、改动布局或版本后重新导出。只在可信本机间传递，摘要用于检查一致性，不能作为发射凭据。

在项目目录用 `python -m tools.acceptance.iq_anchor <私有绑定> --reports <对应组合清单目录> --station-plan <导出文件>` 检查，不进行串口操作。不得同时指定 `--tx`、`--rx`、`--slots`、`--tx-origin` 或 `--rx-lead-us`。核对输出中的站次、坐标和硬件身份后，按上节在经授权的空闲台架上预检和执行一次。回执摘要覆盖全部导入设置及启动实例。导入文件不能自动控制设备，执行不会回写 Hub 的站次进度。

### C5 双收失败后的逐段诊断

**隔离自动心跳。** 后续 `LAB_IQ_SYNC_BENCH` 的 CSI 槽关闭周期性 ANNOUNCE，保留手动查询、应答及接收。镜像标记为 `CSI-LAB/SYNC/NO-ANNOUNCE/1`，计划中记录 `no_announce=true`。所有参与板必须一致。普通 CSI 槽不变。这一开关仅排除本台架主动心跳这一项变量，无法排除外部流量，也不构成严格静默证明。

**重组定位候选。** 在本机 ESP-IDF 环境分别构建下列专用应用。C5 的 `--first-plan` 使用第二版 priority 的相同尾段表。S31 继续使用独立接收镜像。用 `--inspect` 配对后核对 `output/iq-dual-bench-quiet` 中的两份清单。该目录与旧 ILAT 证据分开，须重新绑定正确镜像和启动实例。

```powershell
python -B -m tools.acceptance.iq_dual_build --target c5 --app csi --sync-bench
python -B -m tools.acceptance.iq_dual_build --target c5 --app iq --sync-bench --iram-drain --first-plan
python -B -m tools.acceptance.iq_dual_build --target s31 --app csi --sync-bench
python -B -m tools.acceptance.iq_dual_build --target s31 --app iq --s31-rx-bench
```

只有 C5 清单带 `@IFIRST 1`、计划带 `first_anomaly=true` 且原采样失败、16 项 ITRACE 可以核对时，主机才发一次只读 `IFIRST`。结果按轮号、窗边界、输出下标、环形槽和尾段表交叉检查。样本对和窗口从 0 开始计数。查看 `iq_anchor_report --details` 中对应接收路的 `first_anomalies`。

| 来源 | 解释 |
| --- | --- |
| RAW | 首个重组命中来自未压缩的原始空位标记 |
| PACKED | 压缩样本与标记同值，可能碰撞。任务计数包含未使用的保护区，不能当作实际缺失数 |
| NONE | 重组阶段没有记录命中，仍需查看更早阶段的失败原因 |
| 缺失或不一致 | 保留原判定，禁止推断异常位置、补零或自动补发 |

仅在复现 CH11 的尾部搬运超时时使用。运行 `python -m tools.acceptance.iq_dual_build --target c5 --app iq --sync-bench --iram-drain --trace-plan`，与同一同步台架的 CSI 构建配对。核对 `output/iq-dual-bench-trace` 中的两种板型清单和本轮私有绑定。预检和单次执行均指定 `--reports output/iq-dual-bench-trace`，避免使用常规构建的摘要。诊断版沿用 balance 的 179456 对和 16 段布局，时序门槛不变。

当且仅当接收候选登记 `trace_plan=true`、本轮命中参考且返回未通过校验的 IQ8CHAIN 回执、没有二进制载荷时，台架在归还 CSI 之前查询 `ITRACE 0` 至 `ITRACE 15`。不在采样期间打印，不自动重发或重采。成功时在该接收机的 `result.json → round.receivers → trace` 中逐项查看 `state`、`target`、`ready`、`slack`、`bytes` 和 `staged`。时间余量单位为样本对，20 MSa/s 下除以 20 得到 µs，负数代表迟到，空值代表没有就绪记录。超时、步号不符或布局不符时只登记 `trace_error`。诊断失败不覆盖采样错误，诊断完整也不能把坏段标为通过。

### C5 有线缓存保留台架

仅用于隔离开发。选用 `python -B -m tools.acceptance.iq_dual_build --target c5 --app iq --sync-bench --iram-drain --retained-plan`。先用 `--inspect` 配对同版关闭自动自报的 CSI 槽，使用独立目录 `output/iq-dual-bench-retained-read`，验证配对清单、安装预演、身份与端口。混合接收还要在同目录放置此次配套的 S31 配对清单。旧目录 `output/iq-dual-bench-retained` 的缓存镜像缺少 IHGET。禁止把常规、IFIRST 或无线维护清单混作缓存接收镜像。此处尚无独立供电回传或无线换槽的验收结论。

仅 C5 的 IARM 完整 179456 对通过采集校验后保留原缓冲。串口输出完仍显示 `idle=0`，不能继续采集或换槽。查看 `iq_anchor` 预览的 `retained_bench=true`。预检只读，已授权的该档单次执行还须显式指定 `--release-saved`。普通台架拒绝该参数。执行期间保持 USB 接通，禁止其他工具占用串口。

1. 主机逐路写入、刷盘和回读，校验轮次、启动实例、应用、整段长度、CRC32 与 SHA-256。板端 `IHOLD` 必须确认 UART 已排空且重算整段 CRC 一致。再用 `IHCHECK` 分别核对首尾 4096 B。
2. 所有持有的 C5 均核验通过后，先落盘 `before-release.json`，再逐板复核并仅发送一次 `IHFREE … SAVED`。核对释放应答和同一启动实例的空闲状态后才能自动回 CSI。此处只确认原始字节已保全，发射超时和同窗失败仍按原结果记录。
3. 存储失败、回执丢失、缓存异常或停止未确认时，查看 `result.json` 中的 `recovery_deferred`、`retention` 和 `error`。保持供电，先核对同一启动实例的 `MINFO` 和保留状态。不得重试释放、自动丢弃、复位或重采来替代原段。报告和原件留在私有目录。板载缓存不耐掉电。

#### 首次串口传输失败时只读补救

仅限上述支持 IHGET 的 C5 接收板。要有原轮的 `reservation.json`、`result.json` 和有效的完整采样回执。要求 `recovery_deferred=true`、已确认停发、未释放且未恢复。原配置、Hub 代次、镜像、板卡启动实例和轮次必须一致。缺少回执、板卡掉电或重启后不可使用。保持台架串口独占。

```powershell
python -B -m tools.acceptance.iq_salvage <私有绑定> <原失败目录> --rx <C5的MAC> --reports output/iq-dual-bench-retained-read --epoch <同一Hub代次> --preflight
python -B -m tools.acceptance.iq_salvage <私有绑定> <原失败目录> --rx <C5的MAC> --reports output/iq-dual-bench-retained-read --epoch <同一Hub代次> --read <预检摘要> --out <新的同级目录>
```

预检只查目标板。补读前后均核对 MINFO 和 IHOLD，要求同一冻结段，状态保持 DRAINED 或 PARTIAL，原始与当前 CRC32 相同。即使首传只留下一段残片，也从板端重新读取完整的 358912 B，不拼接残片。总计 88 块，每块 4096 B，末块 2560 B。主机在 20 秒读取时限内对损坏或缺失的块最多额外请求两次。身份、段标识、索引或长度不符时中止。

成功后检查新目录的 `retained.iq8` 与 `evidence.json`，包括整段校验、落盘回读摘要和重读块号。失败时若有 `partial.iq8`，只可结合 `failure.json` 诊断。两种结果均不覆盖原件、不释放缓存、不切槽、不推进站次。保持供电，另行核对释放条件。

### C5 无线只读桥与整窗验证

仅用于已授权的 CH11 隔离台架。**只读仅指桥对冻结缓存的访问。`--execute` 会发起一轮新的无线采集，随后发送管理和数据单播。** 如需抢救上次有线传输失败的原段，使用上节 `iq_salvage`，不要运行本节的执行命令。

三块板全程保持 USB-UART 连接并独占端口。S31 留在 CSI 槽发射，C5 B 是唯一接收板，C5 A 留在 CSI 槽作专用桥。私有绑定的 `devices` 按登记的硬件序列号和 MAC 匹配，只有 A 设置 `bridge=true`。仅 B 通过有线控制换槽、采样、开关无线读取和释放。无线桥不能触发采样、切槽或释放。该流程不接入已发布站次，不使用 `--station-plan`，也不能证明独立供电、无线换槽或多板同步。

#### 选择配套镜像

按本页安装前流程核对两槽 ELF 摘要和清单。使用 `tools.acceptance.iq_dual_build` 的以下参数准备独立候选，桥和接收板分别配对，两份 `c5-pair.json` 不可互相覆盖。

| 板卡 | 应用与配套要求 |
| --- | --- |
| C5 A 桥 | CSI 槽使用 `--target c5 --app csi --mode-bench --retained-radio`，配同组维护 IQ 槽。桥清单须有 `mode_bench=true`、`radio_app=csi`，且 `mode_group` 与两板的 `radio_group` 相同。 |
| C5 B 接收 | IQ 槽使用 `--target c5 --app iq --sync-bench --iram-drain --retained-plan --retained-radio`，配关闭自动自报的同步台架 CSI 槽。接收清单须有 `retained_bench=true`、`radio_app=iq` 和 IHGET 支持。 |
| S31 发射 | 使用关闭自动自报的同步台架 CSI 槽。将对应的 `s31-pair.json` 与 B 的 `c5-pair.json` 放在同一接收清单目录。 |

| 验证范围 | 接收目录与桥目录，均位于 `output/` | 选择方式 |
| --- | --- | --- |
| 三片抽查 | `iq-dual-air-read`、`iq-dual-air-bridge` | 两份清单均不带 `air_window`。指定桥即选此档，读取租约 15 秒。 |
| 整窗回读 | `iq-dual-window-read`、`iq-dual-window-bridge` | 为 A 的 CSI 和 B 的 IQ 上述构建参数分别追加 `--air-window`。两份清单均须有 `air_window=true`，操作时另加 `--read-air-window`，读取租约 30 秒。 |

#### 单轮操作

先设置私有绑定文件路径 `$bindings`、当前 Hub 代次 `$epoch` 及三块板的 12 位小写 MAC。示例只安排一个 2000 µs 时隙。按已安装的镜像选择 `$full`，改变模式、绑定、计划、启动实例或代次后重新预检。

```powershell
$full = $false
$variant = if ($full) { 'window' } else { 'air' }
$airArgs = @(
    $bindings, '--tx', $s31Mac, '--rx', $c5bMac, '--slots', '2000', '--rx-lead-us', '100',
    '--reports', "output/iq-dual-$variant-read",
    '--probe-via', $c5aMac, '--bridge-report', "output/iq-dual-$variant-bridge/c5-pair.json",
    '--epoch', $epoch
)
if ($full) { $airArgs += '--read-air-window' }
python -B -m tools.acceptance.iq_anchor @airArgs
python -B -m tools.acceptance.iq_anchor @airArgs --preflight
```

首条命令仅检查本地清单。预检通过有线 MINFO 确认三板均为空闲、有效的 CSI 实例。检查计划和桥配置中的 `via`、`leaf`、`scope`、`ttl_ms`。三片和整窗的 `scope` 分别为 `ch11-frozen-three-blocks/1`、`ch11-frozen-window/1`。仅在确认允许本轮发射及核验后释放时，另行输入预检最后一行的完整凭据并执行一次。

```powershell
$ticket = Read-Host '本轮预检凭据'
$out = "output/iq-dual-$variant-read/trial-" + (Get-Date -Format 'yyyyMMdd-HHmmss')
python -B -m tools.acceptance.iq_anchor @airArgs --execute $ticket --release-saved --out $out
```

#### 复核证据与异常处理

1. 保留私有目录的 `reservation.json`、`result.json` 和接收板 `<MAC>.iq8`。对照 `air_probe`、轮号和启动实例。仅当停发已确认、`round.trigger_verified=true`、`storage_confirmed=true` 且有线原件和板端冻结段核验一致时，才由 B 的串口发起 IHLINK。经 A 读取 IHOLD、首尾各 4096 B 的 IHCHECK，读取后再次核对 IHOLD。两次均须为 DRAINED，原始和当前 CRC32 相同。
2. **三片**检查 `air_result.blocks`。IHPART 按每片 48 B 划分，零基编号 0、3739、7477 分别取 48、48、16 B。每片须与串口原件生成的 IQB1 帧逐字节一致，记录偏移、长度和帧摘要。即使 `verified=true`，`full_transfer` 仍为假，不能算整段回传。
3. **整窗**按每块 160 B 传输 358,912 B，共 2,244 块，末块 32 B。每窗最多 16 块，无补读时为 141 个窗口请求。检查 `air_result.windows` 的 `first`、`asked`、`received`、`valid` 和 `state`。仅对缺块及块 CRC 错误按 8、4、1 块的上限逐轮缩窗补读。记录 `extra_requests`、`repair_blocks`、`damaged_blocks`、`duration_ms`。要求 `confirmed_bytes=358912`、`full_transfer=true`，重组数据通过整段 CRC32，与有线原件逐字节相同，且 `wireless.iq8` 落盘复读 SHA-256 与原件一致。
4. 两档均需 `air_result.closed=true`、`verified=true`。检查桥仍为原 CSI 实例，有线复核通过，`before-release.json` 保存释放前证据。核对最终 `retention` 中 B 的 `released=true` 及 `restored=true`。若本轮触发失败，可能跳过无线核对而仅按有线规则处理已保全的缓存。仅有释放、恢复或文件存在均不能判无线验证通过。
5. 目标、段标识、位图或块号不符，桥串口响应截断，缺少认证结束回执（`NOEND`），补读耗尽或租约不足时立即停止。进入开链流程后，即使 IHLINK 回执丢失也只在 B 的串口尝试一次 IHOFF。若出现 `AIR_CHECK_UNCONFIRMED` 或 `recovery_deferred=true`，保持供电和接线，保留失败目录，先核对停发、关链、启动实例和缓存状态。禁止自动改走另一档、重发释放、重启或用新采样替代本轮。

可在板卡断开后运行 `python -B -m tools.acceptance.iq_air_report $out`。结果为 `sample_only`、`window_verified` 或 `rejected`。正式核对整窗请使用 `python -B -m tools.acceptance.iq_air_report --require-full $out`，三片记录和缺少释放、恢复证据的记录均不能通过。支持一次传入多个目录，任意一轮未通过即返回非零退出码。

`duration_ms` 仅计分窗传输和补读，`link_elapsed_ms` 从申请开链前计到尝试关链之前，均不含采样和换槽。失败时保留 `stage` 与已完成的窗口记录。不要把本轮无线数据的传输时长作为站次总耗时。

后续整窗验证额外保留主机诊断。两项 `host_timing_us` 均为累计微秒数。`request_to_header` 包含命令发送、桥上处理、无线收发及串口回执头等待，不能由它单独推算空口时延。`body_read` 计串口正文读取。`crc_errors` 最多保存前 16 个错误的零基请求序号、块号、收到的 CRC 和重算 CRC，不保存损坏载荷。离线检查会对照各窗的接收和有效位图验证异常块序号。新增字段前的原始记录仍可复核，不为其补造耗时。

### C5 单板无线监听与原槽恢复

本项用 C5 A 作串口桥，C5 B 作被动接收板。只允许 CH11、单主机独占这座桥、同一时刻一块接收板。首次安装及异常救援需要 B 的 UART，正常执行只打开 A 的串口。窗口外有无线管理流量。此项不证明严格静默、独立电源、跨板同步或空口中存在特定波形。

1. 沿用只读桥的密钥组及普通维护搭档，但另建两份专用镜像。A 的 CSI 构建参数为 `--target c5 --app csi --mode-bench --retained-radio --air-window --remote-snapshot`，B 的 IQ 参数为 `--target c5 --app iq --sync-bench --iram-drain --retained-plan --retained-radio --air-window --remote-snapshot`。这里复用调度代码，不能下发有线触发或业务发射。分别使用 `iq_dual_build --inspect` 检查各自两个槽，核对 `iq-dual-remote-bridge` 和 `iq-dual-remote-leaf` 中的 `c5-pair.json`。不要用旧整窗镜像替代。
2. 按前文流程核对可恢复的现场版和物理身份，确认 Hub 空闲，暂停占用串口的本机 Agent。两个安装清单分别对应实物。运行绑定中的 `devices` 只登记 A 且 `bridge=true`，B 只登记在 `wireless_controls`，`via` 指向 A，分别固定两槽 ELF。保持本机独占，不允许其他主机同时换槽。预检仅查询，开始前再次验证 Hub 代次及设备启动标识。
3. 执行以下单轮脚本。`$epoch` 为本次确认空闲时的 Hub 代次，`$leafMac` 为 B 的登记身份，`$bindings` 指向上述私有绑定，`$out` 为未使用过的目录。用项目 Python 环境执行。预检失败、回执不明或证据不全时停下核对，禁止自动重录。

```powershell
$remote = @('-B','-m','tools.acceptance.iq_remote',$bindings,'--epoch',$epoch,
    '--mac',$leafMac,'--bridge-report','output/iq-dual-remote-bridge/c5-pair.json',
    '--leaf-report','output/iq-dual-remote-leaf/c5-pair.json')
$ticket = python @remote --preflight
if ($LASTEXITCODE -or $ticket -cnotmatch '^[a-f0-9]{16}\.[a-f0-9]{64}$') { throw '预检失败' }
python @remote --execute $ticket --out $out --release-saved
if ($LASTEXITCODE) { throw '保留原目录与供电，检查 result.json，勿重复发令' }
python -B -m tools.acceptance.iq_remote_report $out
if ($LASTEXITCODE) { throw '离线核对未通过' }
```

每次进入 IQ 只受理一轮 `WSNAP`。接收板确认应答发送成功后暂停管理，完成采样才恢复管理。主机通过 `WSTAT` 核对缓存，按缺块位图收齐 141 窗、2,244 块。只有 358,912 B 落盘复读一致、再次查询的原始和重算 CRC 相符，才请求一次 `WFREE … SAVED`。随后确认接收板空闲并自动切回 CSI，检查桥的启动标识未变。成功返回 CSI 槽后仍须按前文恢复现场固件和 Agent。

只有完整读到本次请求的 `NOEND` 诊断及所报数据体时，专用远程监听模式才会把该请求的全部块纳入剩余补读预算。即使这些块逐块 CRC 通过，也要得到新挑战和已认证的结束回执。每次按 16、8、4、1 块依次缩窗，重复块内容必须一致。旧只读桥仍在缺结束回执时停止。板端若无法确认发送回调，后续无线查询也可能失效。

任何阶段失败均保留原目录。若不能排除存在冻结数据，保持供电，禁止复位、刷写、重复释放或把部分前缀作已采。租约到期不会释放缓存。先记录原启动标识、轮次、状态和已收字节，再评估有线救援。

**失败时的有线保全。** 等 60 秒无线租约过期，保持同一启动和原代次。另用仅含 B 的有线登记，指定这块板的 USB 序列号和本轮实际双槽 ELF。以下默认只保全，不释放。工具复核原记录与 `IHOLD`，读取 88 块并核对无线前缀。若固件冻结期间对 `IDIAG` 明确返回忙，则标记缺少该诊断，不推定诊断通过。保全不修改原无线失败结论。

```powershell
$rescue = @('-B','-m','tools.acceptance.iq_remote_rescue',$wiredB,$out,
    '--leaf-report','output/iq-dual-remote-leaf/c5-pair.json','--epoch',$epoch)
python @rescue
if ($LASTEXITCODE) { throw '原件不符，不打开串口' }
$ticket = python @rescue --preflight
if ($LASTEXITCODE) { throw '停止，保留供电和原记录' }
python @rescue --read $ticket --out $newRescueDir
if ($LASTEXITCODE) { throw '有线保全未完成' }
```

只有原 `WSNAP` 已确认、原 `WSTAT` 和有线缓存一致、无 `WFREE` 尝试且仍是 `PARTIAL` 时，才可在预检前决定保存后释放。此时将 `--release-saved` 加入公共参数，预检和读取使用同一参数。完整读盘校验后仅发一次 `IHFREE … SAVED`。先做完整只读保全后为 `DRAINED`，不能再申请释放。救援不自动切槽。

**仅成功轮次可转存研究 H5。** 先选定观察时使用的分量解释，`IQ` 和 `QI` 均不代表已完成标定。下例以 `IQ` 查看，原始字节不重排。输出放在另一新路径，既有文件不会被覆盖。可在 IQ 离线回放中打开，不写正式站次、审核、同步或静默结论。

```powershell
python -B -m tools.acceptance.iq_remote_export $out --order IQ --write $newH5
if ($LASTEXITCODE) { throw '研究包写入未确认' }
python -B -m tools.acceptance.iq_remote_export $out --order IQ --verify $newH5
if ($LASTEXITCODE) { throw '研究包与原始证据不符' }
```

### 独立的 8.192 ms 对照窗

短窗用于检查长窗末尾连续搬运对结果的影响，仅在独立台架使用。构建命令为 `python -m tools.acceptance.iq_dual_build --target c5 --app iq --sync-bench --iram-drain --short-plan`。两块接收板必须使用同一短窗清单和对应的 IQ 镜像。预检和执行均指定 `--reports output/iq-dual-bench-short`，先核对计划包含 `anchor_pairs=163840`。若需要比较长窗，分别安装对应版本并生成新的预检摘要。不能用短窗解释此前长窗的部分数据。

| 台架档位 | 窗长 | 末步 | 预期原始字节 | 验证要求 |
| --- | --- | --- | --- | --- |
| 常规长窗和诊断长窗 | 8.9728 ms | 25 | 358912 | 179456 对，保留旧计划与回执 |
| 预先指定的短窗 | 8.192 ms | 16 | 327680 | 163840 对，固定 7 个尾段，单独记录 |

窗口在预约前锁定。接收和离线复核都检查回执长度、末步、停止位置、周期计数、连续性、签名、原始字节数与 CRC。最后的 B 标记仍计划在 7000 µs，按发端回调上限 7500 µs 计算，短窗名义上还剩 692 µs。收发时间基准不同，是否包含完整目标与三个标记仍须从样本独立验证。短窗的通过次数不能计入长窗统计。

### 延迟对照和完整窗口复核

S31 以发参考为起点，50 ms 后按表时隙发标记和目标。C5 以收到参考后的回调为起点。两者起点有差别。台架 `--rx-lead-us` 默认 0，允许 0 至 600 的整数，传 500 表示两块 C5 预约的回调至采样入口为 49500 µs。发射表不动。预检、执行和复核须对应同一个计划摘要。已经采到的样本不补移、不重标时间，不把本次经验提前量当作硬件标定值。

若要复现长窗尾段改进，构建时用 `--sync-bench --iram-drain --priority-plan`，替换同一命令中的 `--short-plan` 或 `--trace-plan`。在清单中核对 `priority_plan`、`trace_plan` 和完整的 16 项 `anchor_tail`。启动前先把 8、10、12、14 号搬运任务的缓冲留在片内。任务编号从 0 开始。实际末步、连续性与完整字节的验证条件不变。

仅对自有 CH11 台架、发端时序和双路数据完整的记录做以下离线验证。依次在项目 Python 环境、装有 WLAN Toolbox 的 MATLAB（实测 R2025a）、项目 Python 环境中运行。将 ROUND 指向同一轮目录，EXCHANGE 指向新的本机私有子目录。

1. `python -m tools.acceptance.iq_he ROUND --prepare EXCHANGE` 复核预约、原始数据、双路签名与摘要，扫描整窗 IQ、QI 两种解释。保留时隙外的前导候选及歧义。
2. 在 MATLAB 中运行 `addpath('tools/acceptance/matlab'); iq_lab_he_decode('EXCHANGE')`。按请求顺序对每个候选作 HE20 SU MCS0 解调，输出逐项状态。只保留本试验 IQB1 格式的帧。解调流程参见 [MathWorks 的 802.11ax 接收示例](https://www.mathworks.com/help/wlan/ug/recovery-procedure-for-an-802-11ax-packet.html)。运行时的普通采集不依赖 MATLAB。
3. `python -m tools.acceptance.iq_he ROUND --verify EXCHANGE` 重算请求并核对解码回执。检查发送者、帧校验、轮次、槽位、标记、原始切片与目标帧。解码成功但超出 ±400 µs 的帧仍不通过。只有目标事件一致才检查相对时间映射，A、B 拟合后用 V 独立检验。复核结果保存在 `audit.json`，不会改写原采集结果。

检查 `same_event_verified`、`relative_fit_supported` 和 `restored` 三项。即使均通过，仍不能将一次窗口的相对偏移直接用于其他轮，也不能推断 ADC 同步或绝对时刻。请将原始 IQ、请求、解码回执和含帧字节的证据留在本机，禁止把轮次凭据、私有路径或包体写到公开报告。

### 漏检复查和失败诊断

原搜索易漏掉短训练开头受扰但长训练完整的帧。用 `python -m tools.acceptance.iq_he ROUND --prepare ROUND/decoder-dual-ltf --detector dual_ltf` 做第二次全窗搜索。后续 MATLAB 和 `--verify` 都指向这个新目录，保存原 `decoder`。附加分支要求长训练重复系数至少 0.95、两个长训练符号各自匹配至少 0.70、短训练重复至少 0.25 且模板匹配至少 0.35。只增加候选来源，后续身份、时隙、校验和相对拟合标准不变。结果须注明搜索版本，同一采样不能按两轮统计。

只有发射失败、两路数据完整且已恢复的轮次才可做以下诊断。用 `python -m tools.acceptance.iq_partial ROUND --prepare PRIVATE --detector dual_ltf`，PRIVATE 须为原始目录之外的新目录。在本机用上面的 MATLAB 入口处理 PRIVATE，然后运行 `python -m tools.acceptance.iq_partial ROUND --inspect PRIVATE`。检查已提交的帧在各路实际偏差和缺失情况，不生成通过凭据或 H5。批次统计的 `tx_failures` 显示失败阶段，`--details` 保留可核对的发射前缀、提交与回调偏差。迟到的成功回调不撤销超时。

### 双收研究包与批次统计

在轮次目录下的 `decoder` 中完成复核后，用 `python -m tools.acceptance.iq_pair_h5 ROUND ROUND/decoder --write NEW.h5` 创建新文件。把 `--write` 改为 `--verify` 可以从源记录、独立回执和证据重新核对每个字节及元数据。未确认同一目标的记录不导出。要求相对对齐的已发布计划还须通过独立标记核验。导出的 `iq-h5/1` 保留原始双路、事件时刻、有效交集、相对映射和未标定状态。含导入计划时从 `plan.published.station` 读取站次和计划位置，实测坐标未知。此类包统一为未审核的研究数据，原始波形可再次解调，按私有记录保管。

批次复核命令为 `python -m tools.acceptance.iq_anchor_report output/iq-dual-bench-short output/iq-dual-bench-trace output/iq-dual-bench-priority output/iq-dual-bench-priority2 --details`。按任务身份和预约记录去重，逐路重读结果，分开发射、收到参考、完整回读、触发、同目标、相对拟合和恢复情况。分组比较时保留长度、时隙、角色、镜像和接收提前量，不拿不同版本的合计次数证明可重复性。

第二次搜索的 H5 命令将 `ROUND/decoder` 替换为 `ROUND/decoder-dual-ltf`。该版本批次复核使用 `iq_anchor_report <目录> --details --dual-ltf`，不会在两种结果中自动挑选成功者。对已确认同帧但尚未对齐的双收轮次，用 `python -m tools.acceptance.iq_frame_view ROUND --write NEW.html` 查看两条独立时间轴。要求同名 H5 和 `decoder-dual-ltf` 证据。每帧中间五段均为 256 对，第二路各在 ±32 对内搜索。仅标记帧的中间一段参与原相对拟合判断，相邻段只说明相关性变化。

### 复查局部弱相关

在受信本机目录执行，输入须有两路原始 IQ8、预约、结果和完整独立解码证据。只读复算原证据，不能以候选拟合补过原有判据。

```powershell
python -m tools.acceptance.iq_consensus output/iq-dual-bench-priority2/test-01
python -m tools.acceptance.iq_consensus output/iq-mixed-callback/test-06 --dual-ltf
python -m tools.acceptance.iq_frame_view output/iq-mixed-callback/test-06 --consensus --write output/mixed-review-new.html
```

第一条只认 `decoder`，第二条只认 `decoder-dual-ltf`。第三条另需混合双收的同名 H5，输出文件须不存在。点选标记查看各段相关峰、电平以及触及码值上下限的样本对数。电平取两路各自帧中点附近的原始数据，未按峰值移动。五段候选结果见[台账](../design/IQ-07-开发阶段与验收台账.md)。新录制完成独立复验前不改变采集、归档和审核结果。

### 比较双路原始和校正后的功率

使用本机可信轮次目录。每轮需要目录内的 `decoder/` 复核材料和相邻同名 H5，例如 `test-01/` 和 `test-01.h5`。工具会重新核对全部原始字节与证据。相对拟合未通过、重复轮次或校验失败时不生成报告。输出须为新文件。

```powershell
python -m tools.acceptance.iq_pair_view output/iq-dual-bench-priority2/test-01 output/iq-dual-bench-priority2/test-02 output/iq-dual-bench-short/test-04 --write output/iq-ch11-review.html
```

用浏览器离线打开 HTML。概览每 128 对取平均功率，帧附近每 8 对取平均功率。校正仅改变第二路横坐标，按有效交集裁切，不插值、不修改 IQ。页面只含抽取的功率、机型和相对时间等摘要，仍按实验记录管理。图示轮次经过筛选，成功率需另看全批次统计。

## 无设备回放 IQ H5

无线单次监听包只列文件与接收段，随机轮次标识保留在原件中。查看波形时，采样时长以毫秒计，回读耗时以秒计。补读计数为额外请求的块数，同一块可能多次计入。检查界面中的削顶与功率变化提醒，不要凭完整回读或 CRC 通过直接作出质量判定。

在构建了开发版网页的项目目录，选用独立空目录和未占用的本机端口。先停用不必要的网络共享。以下示例仅用本机回环地址，文件可按需增减。

```powershell
python -m csi_lab --root tmp/iq-replay-lab --port 18870 --iq-replay output/iq-mixed-callback/test-06.h5 --iq-replay output/iq-dual-stream/trial-03.h5
```

打开 `http://127.0.0.1:18870/#observe`，进入「IQ 回放」，在「IQ H5 回放」选择文件、轮次和接收段。只回放启动时点名的受信常规文件，不需要绑定设备，也不会将文件导入项目。未指定文件时不显示此面板。同内容只登记一次。文件被替换时须先核实来源，再重启这个临时实例重新登记。用 Ctrl+C 结束回放服务。

可访问此 Hub 的用户均可读取文件名、波形、计划位置和审核备注。不要在面向他人的免登录实例挂载私有数据。现有 H5 最大 272 MiB，所有原始段累计最多 256 MiB，单段最多 32 MiB，最多 1024 段。拒绝链接、外部数据、虚拟映射和过滤压缩。S31 有缺口长流的额外限制见[回传台架](IQ回传台架.md#有缺口的-esr2-研究包)。

## 在开发 Hub 运行 CH11 主动双收

此入口会控制三块板并可能发射。只在获准进行短时试验的环境使用。先确认现场没有录制、待回读或待复核工作，释放三个串口。使用独立开发库、仅本机访问的管理入口和已核验的静默台架双槽镜像。不要把现场数据库传给开发版。只看回放时沿用上节的命令，无需开此开关。

在已构建开发版网页的项目目录运行以下示例。登记文件含三块有线板的真实身份和镜像摘要，保存在本机，不随文档分发。

```powershell
python -m csi_lab --root tmp/iq-anchor-lab --port 18871 --iq-bindings output/iq-dual-bench-quiet/bindings-private.json --iq-anchor
```

1. 核对三块板在开发库中的实际身份。使用已发布的 CH11 单轮计划，参考板和业务板为同一台。S31 发射时两块 C5 接收，C5 发射时另一块 C5 和 S31 接收。两路均为 20 MS/s、179456 对样本。每个时隙一个业务帧。标记固定在 1000、3500、7000 μs。可将首个业务时隙放在 2000 μs，第二个可选时隙放在 4500 μs。
2. 在「IQ 站次」选站，核对 BS、两个 UE 和发射时隙。勾选本轮授权后点「核验双收设备」。该步只查询板卡，不换槽、不发射。切站、回执过期或板卡重启后须重新核验。
3. 再次勾选本轮发射和位置接线确认，点「确认发射并双收一次」。两块接收板自动切入 IQ，发射板留在 CSI 槽。等待回读、原件校验和回切结果。断网后先查询原站历史，不能依据网页超时推断没有发射。
4. 在站次或数据中心分别查看两路，核对段长、摘要和恢复状态。触发回执不能证明采到了同一帧。未经解码的双收仅提供研究导出与拒收。出现隔离、未确认回切或缺段时停止后续操作，保留原件和回执，按板核对当前应用和缓存。试验结束后恢复现场固件并核对 Agent、设备身份及空闲状态。

### 独立验证双收业务帧

需要本机已安装 MATLAB 和 WLAN Toolbox，项目目录中保留 `tools/acceptance/matlab/iq_lab_he_decode.m`。用已核实的本机可执行文件绝对路径，在上节命令末尾加 `--iq-matlab "D:\Applications\MATLAB\R2025a\bin\matlab.exe"`。该路径仅为 PC-A 示例。未设置时不调用外部软件。只处理已有待审组时可完全省略设备清单和主动发射参数，使用原来的独立开发库。

```powershell
python -m csi_lab --root tmp/iq-anchor-lab --port 18871 --iq-matlab "D:\Applications\MATLAB\R2025a\bin\matlab.exe"
```

1. 新录制完成时，两路完整、发射时序及恢复均已确认，才会自动启动独立解码。已存在的记录不会批量处理。先在「IQ 站次」或「数据 → IQ」选择待审双收记录，查看解码状态。解码使用本机临时文件，限制为 180 秒，不占用板卡。
2. 只有本机管理员可以对未验证的完整待审组重新解码。重试只读取两段原件，无法补回漏发的业务帧。不要用重新录制代替重新解码。若页面显示发射超时，先核对发射提交数、回调数、接收段和回切状态。
3. 同帧成功后分别核对两路的业务帧区间和质检。相对拟合单独显示漂移、偏移及独立标记残差。要求同帧的计划可由人工决定是否通过。要求采样对齐的计划仍不能通过。普通 H5 只可在审核通过后下载。

在 IQ 站次或已挂载的双收研究 H5 中，如果同帧已核对但相对拟合失败，可查看具体原因。遇到局部标记过弱或多峰时，页面显示第一个未通过的标记、归一化相关峰值和阈值。该分数只描述标记的局部匹配，峰值超过阈值时仍需检查唯一性。两路各自的时间零点都在本路窗口起点。

### 离线复查开发 Hub 未发完的双收轮次

仅在可信、已停止的独立实验库完整副本上运行。副本包含同一次录制的 `run-private.json` 及 `store/`，后者保留 `.hub.lock`、`lab.sqlite` 和 `objects/`。若仍有 WAL、SHM 等文件，应在原实验库正常关闭并完成检查点后重新复制，禁止删掉旁文件强行读取。只支持两路原件都已保存且发射失败回执可验证的记录。

1. 在 CSI Lab 项目根目录运行下列命令。录制 UUID 取自副本 `run-private.json` 的 `run_id`，保留连字符。交接目录使用副本以外的全新本机私有路径。

   ```powershell
   python -m tools.acceptance.iq_hub_partial "<副本目录>" --run-id "<录制 UUID>" --prepare "<交接目录绝对路径>"
   ```

2. 在 MATLAB 的项目根目录执行 `addpath(fullfile(pwd,'tools','acceptance','matlab'))`，再执行 `iq_lab_he_decode('<交接目录绝对路径>')`。需要 WLAN Toolbox。交接文件含原始 IQ、设备身份和解码帧，勿上传或提交。
3. 使用同一副本、录制编号与交接目录，核对解码结果和发射回执。

   ```powershell
   python -m tools.acceptance.iq_hub_partial "<副本目录>" --run-id "<录制 UUID>" --inspect "<交接目录绝对路径>"
   ```

`not_queued` 表示发端没有提交的帧。`receivers[].missing` 表示本路未核对到的已提交帧。帧头索引从本路第 0 对起算，时间偏差相对于标称时隙，未校正时差。复查不会写回数据库、重发、改变审核结论或补发正式 H5。

## 在开发 Hub 运行 C5 无线单轮监听

这是 IQW1 试验入口。只允许本机管理员在专用实例操作。现场 CSI 0.5.0 没有此能力。只需要查看结果时，按上节挂载已导出的 H5，不连接板卡。

1. 按 [C5 单板无线监听与原槽恢复](#c5-单板无线监听与原槽恢复)准备 A、B 两块板和私有绑定。专用桥 A 的 CSI 和 IQ 镜像摘要前缀分别为 `66e33a5b4d873ac2` 和 `1d87b7be4380ab87`。B 使用第二版，摘要前缀分别为 `06df5b0ab988e1f3` 和 `aa09da70ca07aa15`。平台核对[完整 ELF 摘要](../../csi_lab/iq_capture_remote.py)，不得用第一版代替。正常采集只打开 A 的串口。
2. 在下节的私有档位清单中给 B 登记 `readout="iqw1"`、`profile="c5-iq8-20m-179456"`、`center_hz=2462000000` 和 B 的实际物理身份与 IQ 摘要。分量解释暂用 `"IQ"`，`order_verified` 和 `silence_verified` 均为 `false`。不要将清单和板卡标识提交到仓库。
3. 在频段监听中选择「C5 无线监听 · 单轮」，指定 B 接收、A 桥接，绑定一个 UE 点。无需 BS。仅限 CH11、无同步、回读后继续、单站一次。计划发布不会占用板卡。无线管理和回传会发射，尚未用独立仪器验证采样窗静默，不用于严格静默任务。
4. 在本站确认允许管理通信后点「核验无线设备」。复核位置和两块板后点「确认并开始无线监听」。Hub 再次检查双方、应用和授权。B 从空闲 CSI 切到 IQ，采集 8.9728 ms，整段写盘并复读一致后才确认释放。确认 B 已空闲、桥未重启，再切回 CSI。试验预留约半分钟，界面掉线先查站次记录，勿重复提交。
5. 完整记录先待审，待审时只能研究导出。无线回读耗时不计入采样时长。若释放、身份或回切不明，保留供电和原启动实例，检查本组异常和缓存，禁止强制重启或直接重录。Hub 意外停止后不会自行恢复录制，`release_unconfirmed` 表示最后一次持久记录尚未确认是否释放，需要重新核实板端状态。

## 启用开发版

Hub 默认不自动探测双应用设备。绑定清单和采样档位均存放于本机私有目录，不能从浏览器提交镜像或端口。未完成台架验收的档位只在专用临时实例测试，不登记为正式能力。

- `--iq-bindings <文件>` 读取 `{"schema_version":1,"devices":[]}` 结构。把安装检查输出中已核验的对象放入 devices，包括 mac、serial、model、csi_elf、iq_elf。唯一无线桥应标记 bridge。仅在可信设备清单中登记实际装入的两份 ELF 摘要。
- `--iq-profiles <文件>` 读取 `{"schema_version":1,"profiles":[]}` 结构。每项绑定 physical_id、profile、iq_elf、center_hz、order、order_verified、silence_verified。清单中必须至少有一个有效条目，无已验项目时省略对应参数。C5 和 S31 的短段分别为 `c5-iq8-20m-179456` 和 `s31-iq8-20m-179456`，S31 大段为 `s31-iq8-20m-8257536`。每个频点分别登记。
- 单板验证使用 `python -m tools.acceptance.iq_capture --help`，先 preflight，再持同一启动标识执行显式 observe。需要完整回读和分轮留证时使用 `python -m tools.acceptance.iq_wired --help`，为 C5 双槽指定带 `-uart4m` 后缀的档位。切换前检查身份与空闲状态，结束后确认原应用。采集失败时先检查保留的字节、错误回执及当前启动实例。
- 计划页选择 IQ 监听，使用 UE 点和有线接收板。全程静默需要独立验证。只要求采样窗内静默时，明确选择对应范围。确认位置后才开始，完整组待人工审核，拒收后可补采。只有已通过的完整组允许常规导出。待审与拒收的完整组可作研究导出。
- 观测入口仅保留最新一段用于显示，锁屏或断网后停止续租，不自动复采。观测短段之间有回读间隙。持续流、无线回传和同事件证明各有单独验收项。
- S31 长快照的受控分块试验见[平台接入](IQ回传台架.md#开发版中的分块录制)。普通档位不填写 `readout`。
