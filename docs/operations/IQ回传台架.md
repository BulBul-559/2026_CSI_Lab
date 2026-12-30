# S31 IQ 回传台架

[有线接线与恢复](IQ有线验证.md) · [采样与长时观测](../design/IQ-04-板端采样与长时观测.md) · [验收台账](../design/IQ-07-开发阶段与验收台账.md)

本页适用未发布的单板实验。旧长窗 IQB1 和 ESR2 使用常规 S31 CSI，双长度 IQB1 使用经核验的系统复位版 CSI，各自独立安装、登记和验收。板端固定在 2,462 MHz、20 MSa/s，接收 IQ8。每对样本占 2 字节。实验不安排无线业务发射。命令行台架独立保存证据，开发 Hub 使用隔离库。

| 目标 | IQB1 分块快照 | ESR2 有界长流 |
| --- | --- | --- |
| 数据路径 | 采一次，PSRAM 保留整段，USB-UART 按块读回 | USB-UART 控制，千兆以太网实时接收 UDP |
| 一轮窗口 | 8,257,536 对，标称 412.8768 ms。双长度版另支持 179,456 对，标称 8.9728 ms | 1–10 整秒，向下取整到 672 对的整包 |
| 处理缺失 | 只重读同段受损块，有次数和租约限制 | 保留真实缺口和连续区间，不能重拉 |
| 必查结果 | 原始长度、块与整段 CRC、落盘摘要、缓存释放、CSI 恢复 | 终止证据、首尾、缺口、磁盘复读、CSI 恢复 |

两条路径均不确认 I/Q 顺序、射频静默或跨板同步。下文 `QI` 是试探解释，保留原始字节。静态构建成功、进程正常退出或恢复 CSI，均不足以单独证明采样有效。

## 选择和准备镜像

在 `projects/CSI_Lab` 目录操作。[双长度版](#s31-双长度分块快照)使用单独的构建和配对流程。以下步骤用于旧长窗和 ESR2。先按[有线台架](IQ有线验证.md)准备 ESP-IDF v6.1、封存的历史源码、CSI 密钥和常规 S31 CSI 构建。按需选择一条 IQ 构建命令。常规报告位于 `output/iq-dual`，两个实验分别使用 `output/iq-dual-blocks` 和 `output/iq-dual-stream`。

```powershell
python -m tools.acceptance.iq_dual_build --target s31 --app iq --blocks-bench
python -m tools.acceptance.iq_dual_build --target s31 --app iq --stream-bench
```

单独编译 IQ 时不自动生成配对清单。取两份报告中的 `work`，分别作为 `$csi` 和 `$iq` 的 `tmp/<work>` 路径。以下离线检查核对二进制、源码、槽位及分区摘要，仅在清单不存在时新建配对文件。已有清单必须与本次配对完全一致。

```powershell
$py = '.venv\Scripts\python.exe'
$csi = Read-Host '常规 S31 CSI 构建目录'
$iq = Read-Host '此次 S31 IQ 构建目录'
$kind = Read-Host '选择 blocks 或 stream'
@'
import json, sys
from pathlib import Path
from tools.acceptance.iq_install import load_pair
csi, iq, kind = sys.argv[1:]
pair, _ = load_pair(Path(csi), Path(iq))
if kind not in ("blocks", "stream") or pair["target"] != "s31" or not pair.get(kind + "_bench"):
    raise SystemExit("S31 镜像种类不符")
target = Path("output/iq-dual-" + kind) / "s31-pair.json"
text = json.dumps(pair, indent=2, sort_keys=True) + "\n"
if target.exists():
    if json.loads(target.read_bytes()) != json.loads(text):
        raise SystemExit("已有清单不匹配，先另存旧台架记录与绑定")
else:
    with target.open("x", encoding="utf-8") as fd:
        fd.write(text)
print(target)
'@ | & $py -B - $csi $iq $kind
```

若不匹配，停止操作。按[安装与恢复](IQ有线验证.md#安装与恢复)单独确认安装。已迁移的板无需清理旧 model。**不要使用单应用的 flash_args 或复用其他实验的绑定。** 仅在核对安装结果后，把本机的有线设备登记保存为选定目录的 `bindings-private.json`。两份 ELF 摘要必须与 `s31-pair.json` 中的 `elf_sha256` 一致。S31 为独立设备，`bridge` 保持关闭。仅在验证 RTS 对应 EN 的接线上使用 `"iq_reset":"uart_rts"`。本机 S31 曾在软件重启进入 IQ 时出现 PSRAM 初始化失败。

## 共同操作规则

1. 每轮只测试已登记的一块 S31。确认设备、Hub 和 Agent 无采集、切换、观测或待回读缓存。关闭串口助手，隔离其他使用设备的进程。USB-UART 在 CSI 下为 921600 baud，切入 IQ 后为 2 Mbaud。
2. 在已授权的 `GET /api/v1/snapshot` 读取本轮 `hub_epoch`。同机串口互斥要求一致的 Hub 代次、操作账号及临时目录。Hub 重启后重新获取，不能用任意字符串代替。
3. 命令不带 `--preflight` 或 `--execute` 时只查本地清单。`--preflight` 仅读取 CSI 的 `MINFO`，要求空闲、已确认、MAC 和双槽 ELF 一致。第二行输出的 `boot` 是本次 CSI 启动标识，共 16 位小写十六进制。
4. 仅在明确要执行本轮监听时使用 `--execute`。每轮重做预检并选择从未使用过的新目录。目录父级必须存在。执行前再次核对启动标识，后续按 CSI → IQ → 单轮接收 → 核验 → CSI 处理。失败后不自动重新采样。

```powershell
$py = '.venv\Scripts\python.exe'
$mac = Read-Host '已登记 S31 的 12 位小写 MAC，不含分隔符'
$epoch = Read-Host '本轮 hub_epoch'
```

## S31 双长度分块快照

此候选只用于已经完成[系统复位版 CSI 安装与核验](IQ有线验证.md#s31-自主换槽诊断)的 S31。CSI 槽必须仍为该静默版，IQ 槽必须仍为原普通版。保留原长窗台架命令和证据目录，双长度版单独建档。

1. 用 `python -m tools.acceptance.iq_dual_build --target s31 --app iq --short-blocks` 构建，再用 `python -m tools.acceptance.iq_dual_build --inspect <系统复位CSI工作目录> <双长度IQ工作目录>` 检查配对。`output/iq-dual-s31-blocks/s31-pair.json` 须同时包含 `s31_core_reset`、`blocks_bench` 和 `short_blocks` 三个真值。
2. 使用 `python -m tools.acceptance.iq_install <系统复位CSI工作目录> <双长度IQ工作目录> --port <串口> --serial <USB序号> --mac <板标识> --short-blocks` 预检。确认设备空闲、身份和双槽相符后，明确安装时再加 `--install`。该入口仅写 IQ 槽，逐字节复读并核对保护区和原 CSI。不要附加 `--iq-only`、`--s31-core-reset` 或清理参数。
3. 在新目录建立与本次安装输出一致的单板登记，使用 `"iq_reset":"software"`。按共同规则获取本机互斥代次。以下示例按短窗预检，若在双长度版上验长窗，只改 `--pairs` 为 `8257536` 并重新预检。

```powershell
$dir = 'output/iq-dual-s31-blocks'
$b = @("$dir/bindings-private.json", '--reports', $dir, '--mac', $mac, '--order', 'QI', '--epoch', $epoch, '--pairs', '179456')
& $py -m tools.acceptance.iq_uart_blocks @b
& $py -m tools.acceptance.iq_uart_blocks @b --preflight
```

4. 确认启动标识后按下节的单轮命令操作，输出改用双长度实验目录下的新路径。短窗用 `QBINFO 179456`，22 块为 21 × 16,384 B 加末块 14,848 B，总计 358,912 B。长窗保留 `QBINFO` 和 1,008 个完整块。控制器须先核对长度、块大小和块数，再用本次挑战发一次 `QBCAP`。禁止用长窗补齐短窗或对缺块重新触发。新双长度通道发生异常时停止，保全回执并核查缓存状态。下节的自动放弃仅适用于旧长窗命令行台架。

## IQB1 分块快照

无需网口。预留至少 33,030,144 字节空闲磁盘。2 Mbaud、8N1 仅传输原始数据就需约 82.58 秒，还会有串口周转、重读和落盘时间。等待完成期间保持供电和串口独占。

```powershell
$b = @('output/iq-dual-blocks/bindings-private.json', '--mac', $mac, '--order', 'QI', '--epoch', $epoch)
& $py -m tools.acceptance.iq_uart_blocks @b
& $py -m tools.acceptance.iq_uart_blocks @b --preflight
```

检查预检输出后单独执行。

```powershell
$boot = Read-Host '本轮 CSI boot'
$out = 'output/iq-dual-blocks/trial-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
& $py -m tools.acceptance.iq_uart_blocks @b --execute $boot --out $out
Get-Content "$out/result.json" -Raw -Encoding UTF8
Get-FileHash "$out/capture.iq8" -Algorithm SHA256
```

- IQ 核对 `MINFO` 和 `INFO`，要求连续 PSRAM 容量足够。`QBINFO` 给出一次性挑战，5 秒内仅触发一次 `QBCAP`。`QBGET` 读取 1,008 块，每块含 36 字节头和 16,384 字节载荷。头包含段标识、序号、字节偏移、长度与 CRC32。
- 主机逐块确认，每次读限时 420 ms。短读或块 CRC 错误时，同一块最多补读 2 次。段标识或序号错误立即终止。主机采集回读限时 170 秒，板端缓存空闲 12 秒或总计 180 秒即过期。缓存持有时拒绝换槽。
- 完整重组后核对整段 CRC32，写入并同步磁盘，再读文件核对 SHA-256。`QBSAVE` 只有在所有块均发送且整段 CRC 匹配时才能确认释放。失败时尽力用 `QBQUIT` 放弃缓存。放弃、超时或释放回执丢失均不能视为成功。
- **通过条件**为 `result.json` 中 `success`、`restored`、`capture.verified`、`capture.released` 全为真，`capture.abandoned` 为假，`capture.confirmed_bytes` 和 `capture.iq8` 均为 16,515,072 字节，文件摘要与 `capture.sha256` 一致。记录 `retries`、`retry_indices`、`short_reads`、`crc_errors` 和 `elapsed_ms`，区分可恢复的传输问题与采样问题。

### 从分块长段生成和复读 H5

只读取已保存的 `capture.iq8`、`before-recovery.json` 和 `result.json`。工具先比对回程前后的采样证据、镜像和板卡身份，要求缓存已确认释放且未放弃，重新检查 DATA 回执、长度、CRC32 和原始 SHA-256，再以 `iq-h5/1` 保存。它不访问串口、网络或项目库。H5 含设备标识和台架记录，应保留在私有目录。

```powershell
$trial = 'output/iq-dual-blocks/trial-01'
$h5 = "$trial.h5"
& $py -m tools.acceptance.iq_blocks_h5 $trial
if (-not (Test-Path -LiteralPath $h5)) {
    & $py -m tools.acceptance.iq_blocks_h5 $trial --write $h5
}
& $py -m tools.acceptance.iq_blocks_h5 $trial --verify $h5
```

首行工具命令只在内存中往返。首次保存时执行 `--write` 创建全新文件并复读，已有文件直接用 `--verify` 对照原记录，禁止覆盖。H5 的 `raw` 按原始顺序保存为 `int8[8257536,2]`，段内范围为 [0, 8257536)，按样本对计数。可用 `csi_lab.signal.iq_h5.read_capture(path)` 独立读取字节和元数据。原始台架报告保存在元数据的 `wire` 中，未进行审核。

`h5_roundtrip=true` 表示字节、采样参数、区间、质检和台架证据均与原记录一致。另看 `trial_success`、`auto_restored` 和 `trial_error` 判断当时自动流程结果。人工事后恢复不回写台架报告。质检阈值只作提示，分量顺序仍未标定。

## ESR2 有界长流

仅限专用千兆直连。保留 USB-UART，板为 `169.254.195.90`，本机网卡为 `169.254.195.89`，UDP 源和目标端口均为 `55031`。`--nic-mac` 必须是本机这块网卡的单播 MAC。确认本机地址唯一，防火墙允许该直连来源，端口空闲，接收进程和磁盘有持续约 40 MB/s 的净写入能力。建议先验证 1 秒，再做独立的 10 秒试验。

| 请求 | 报文数 | 目标样本对 | 原始字节 | 标称窗口 |
| --- | ---: | ---: | ---: | ---: |
| 1 秒 | 29,761 | 19,999,392 | 39,998,784 | 0.9999696 秒 |
| 10 秒 | 297,619 | 199,999,968 | 399,999,936 | 9.9999984 秒 |

开始前要求剩余空间至少为原始字节的 1.25 倍加 32 MiB。运行中触及 32 MiB 保留空间即停止。

```powershell
$nic = @(Get-NetIPAddress -AddressFamily IPv4 -IPAddress 169.254.195.89 -ErrorAction Stop)
if ($nic.Count -ne 1) { throw '请核对直连地址' }
$adapter = Get-NetAdapter -InterfaceIndex $nic[0].InterfaceIndex -ErrorAction Stop
$adapter | Format-Table Name, Status, LinkSpeed, MacAddress
$nicMac = ($adapter.MacAddress -replace '[:-]', '').ToLowerInvariant()
$s = @('output/iq-dual-stream/bindings-private.json', '--mac', $mac, '--nic-mac', $nicMac, '--order', 'QI', '--seconds', '1', '--epoch', $epoch, '--nic-stats')
& $py -m tools.acceptance.iq_stream_bench @s
& $py -m tools.acceptance.iq_stream_bench @s --preflight
```

确认适配器、链路和预检输出后单独执行。长流工具的 `--seconds` 只接受 1 至 10 的整数。下次调整秒数时重新生成 `$s` 并重做预检。

```powershell
$boot = Read-Host '本轮 CSI boot'
$out = 'output/iq-dual-stream/trial-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
& $py -m tools.acceptance.iq_stream_bench @s --execute $boot --out $out
Get-Content "$out/result.json" -Raw -Encoding UTF8
& $py -m tools.acceptance.iq_stream --verify --output-dir "$out/stream"
```

- `STINFO` 报告千兆就绪才允许 `STSTART`。主机约每 400 ms 发送 `STKEEP`。撤销授权、写入故障或 1 秒未收到有效数据时请求 `STSTOP`。板端租约约 2 秒，另设样本数和运行时限。终止回执要求本次实例相符，成功还要求产出样本数、发送报文数、积压和计时符合窗口。
- `stream/samples.iq8` 只存实际接收的数据。每报文 32 字节头、1,344 字节载荷。主机按绝对样本序号排序，重排窗口默认 64 包，识别重复、迟到、异实例和冲突。缺口不补零，`index.jsonl` 给出连续区间、实际文件偏移和缺失范围。按索引分段分析，不能将相邻文件字节当成连续时间。
- **通过条件**为 `result.json` 的 `success`、`restored` 和 `stream.complete` 均为真。`stream/status.json` 须有 `evidence.stop_confirmed=true`、`evidence.terminal.status=OK`，`start_known` 和 `end_known` 均为真，`recorded_pairs` 与目标一致，`gaps`、`missing_pairs`、`malformed`、`late` 均为零，复读的索引、长度和 SHA-256 一致。同步记录 `longest_seconds`、`duplicates` 和 `reordered`。ESR2 没有板端整段 CRC，主机 SHA-256 只能验证写入后的文件。
- 审阅复读输出中的 `complete`。有缺口的记录也可能通过文件一致性复读。链路未启动且已确认 IQ 空闲，或收到终止回执且残段落盘通过核对时，工具可恢复 CSI，同时保留 `success=false`。没有启动的试验可能没有 `stream` 子目录。

### 检查主机吞吐与缺口

Windows 可选 `--nic-stats`。只输出计划时不读网卡。`--preflight` 增加一次计数预检。`--execute` 在切换前读取，若有长流状态文件，再在执行及恢复流程返回后复读。采样期间不轮询网卡，不改动适配器。IPv4 地址必须处于 Preferred 状态，接收速率为 1 Gbit/s，MAC 与清单一致，前后接口索引与 GUID 相同。计数回退、网卡变化或后读失败时返回非零，另查 `result.json` 核实采集和 CSI 恢复结果。

成功记录的 `nic.json` 以 `run_epoch` 关联本轮，`before`、`after` 均依次为单播接收、接收丢弃、接收错误。计数覆盖切换与恢复，可能包含同一端口其他流量。跨轮比较使用独立目录副本，每个 `--trial` 指向一轮根目录，名称不能重复。

```powershell
& $py -m tools.acceptance.iq_stream_report --trial old=output/iq-dual-stream/trial-03 --trial new=output/iq-dual-stream-rx/trial-01
```

离线工具核对 `reservation.json`、`result.json`，按执行阶段复查 `before-recovery.json`、`stream` 三件套及可选的 `nic.json`。检查镜像和实例、原始字节摘要、终止与回程、各层包数与缺口分布。报告不输出板卡标识。旧数据缺少的证据显示为 `null`。复核通过只表示记录相符。

**观察发包间隔。** 这版 S31 每个 4,032 B 的 DMA 数据块对应 3 包，每包 672 对，单包数据覆盖 33.6 µs。发送任务按累计样本数安排提交时刻，调度延迟后相邻成功提交尝试的起点至少间隔 20 µs。采样任务不等待发送，环形缓冲写满会停止并报告 `RING_FULL`。报文内的微秒时间戳根据采样序号计算，不能据此测出实际上网间隔。

报告中 `timeline.common_gap_sizes` 表示缺口宽度，`common_gap_start_intervals` 表示相邻缺口起点之间的包数，各取频数最高的 5 项。`gap_start_mod3_counts` 按从 0 开始的首个缺失包编号除以 3 的余数分桶。即使详情仅显示前 24 处，这三项也使用完整索引。三包分组只适用于上述 DMA 配置，分布只用于排查，不能证明丢包原因。

在 `stream/status.json` 的 `evidence` 中，`stop_requested` 表示主机是否请求提前停止，`stop_confirmed` 表示是否确认本轮终止。正常到达目标可以只有后者为真。`host` 分开报告首包延时、收到终止回执时和此后的收包数、排空等待、重排余量及放弃的报文。排空完成仍须核对缺口。状态文件在临时文件同步并复读后一次性发布，不覆盖已存在的文件。

**异常分支。** 串口出现非协议输出时立即请求一次停止。只在剩余时间内等待同一实例的终止回执，最多再等 1 秒，连续 16 次非协议读取就退出。额外输出只在 `unexpected_uart` 记录首见时间、读取次数、字节数和是否出现 `task_wdt` 文本，不保留串口原文。出现此类输出的轮次始终失败。错实例、错误响应和畸形协议回执直接按未确认停止处理。无有效回执时禁止自动切回，待设备空闲、原启动实例和两槽身份均已独立核对后再单独恢复。

网卡标识变化或计数回退时，`nic-unavailable.json` 只记本轮标识和原因，不生成差值。旧记录若没有此文件且没有 `nic.json`，只说明缺少可用计数。不能将缺失值当作零。

以下命令均不接板。合成源按 64 包一组供给，默认按 40 MB/s 模拟，`--speed 2` 和 `--speed 4` 可模拟更高负载。回环模式仅连接本机 `127.0.0.1` 的两个临时 UDP 端口，预存 15,040 包再计时接收，排除 Python 发包速度的影响。两种模式均使用临时目录，结束后只保留控制台输出。预存量可能大于操作系统实际允许的缓冲，需核对 `socket_buffer_bytes`。合成或回环缺包时退出码为 1。

```powershell
& $py -m tools.acceptance.iq_stream_load --simulate 10
& $py -m tools.acceptance.iq_stream_load --simulate 1 --speed 2
& $py -m tools.acceptance.iq_stream_load --loopback python
& $py -m tools.acceptance.iq_stream_load --loopback auto
```

在实板试验结束后，可以只读复核 `stream`。以下三个计数按**单播接收、接收丢弃、接收错误**排列。若未记录同一网卡、同一轮次的起止值，直接省略 `@counters`。计数重置或混入其他业务时，不做差额归因。

```powershell
$counters = @()
if (Test-Path -LiteralPath "$out/nic.json") {
    $stats = Get-Content "$out/nic.json" -Raw -Encoding UTF8 | ConvertFrom-Json
    $counters = @('--nic-before') + @($stats.before) + @('--nic-after') + @($stats.after)
}
& $py -m tools.acceptance.iq_stream_load --audit "$out/stream" @counters
```

工具复读索引和样本 SHA-256，列出前 24 处缺口的样本对范围、开始时刻与持续时间。完整缺口列表仍在 `index.jsonl`。未知尾部不计入缺口。只读审计退出成功表示复核完成，仍需按上文检查整轮验收条件。

| 排查位置 | 重点核对 |
| --- | --- |
| 板端与网卡 | 比较 `board.sent` 和 `nic.unicast`、`nic.discarded` 的增量之和。差额仅作观察，不能单独确定丢包原因。 |
| 套接字 | 专用直连请求 64 MiB 的 `SO_RCVBUF`，将系统回读值与请求值分开记录。Windows 仅在原生 `SO_RCVTIMEO` 回读确认为 50 ms 时启用 `winsock_rcvtimeo`，其余沿用 Python 超时。两条路径均等到停发后的一次完整空闲读取才结束排空。 |
| 主机 | 新版 `status.json` 中的 `evidence.host` 记录实收、入队及处理数。每批最多 32 包，队列上限 8,192 包。队满立即发出故障信号，保留已入队的数据。分别核对 `overflow_packets`、`aborted_packets`、`unprocessed_packets` 和 `queue_peak_packets`。旧档案没有这些计数，不能把落盘量替作入队量。 |
| 落盘 | `host.payload_MB_s` 以首包读取至最后一批处理的时间计算，不含最终刷盘。压测中的 `load.MB_s_including_finalize` 另计线程启动、排空与最终刷盘，不含事后复读。对照最长接收间隔、最大排队时长和最慢批次，区分接收停顿与写入积压。 |

**本机对照**。10 秒合成源实收、入队和落盘均为 297,619 包，复读 199,999,968 对，零缺口，队列峰值 256 包，处理速率 39.990 MB/s，含收尾为 39.043 MB/s。交替运行两种回环各 3 次，6 次均收齐 15,040 包。Python 超时和 Windows 原生超时的处理速率中位数分别为 41.244 和 54.686 MB/s，含收尾分别为 35.177 和 45.110 MB/s。这些值仅对应本次主机负载。回环和内存供给都没有经过实体网卡，仍须用实板核对网卡丢弃、主机队列与完整采样窗口。

### 在网页逐段查看长流

1. 在本机开发 Hub 进入「观测 → IQ 回放 → S31 长流实验 · 离线回读」。选择「长流数据与索引」，同时选取同一轮 `stream` 下的 `status.json`、`index.jsonl` 和 `samples.iq8`，点「核验文件」。只用已停止写入的原件。
2. 在「长流时间轴」展开「逐段查看」。每页 8 处缺口，可切换连续段、跳到缺口前一段末尾或后一段开头，也可返回最长段。绝对样本起点从 0 开始，以 I/Q 对计，区间含起点、不含终点。未知尾部不推算。窗口遇到段尾即停，不跨缺口拼接。
3. 首次在本机核对整件摘要及索引。S31 UART 控制的记录还会核对计划窗口、整包边界、终止回执、板端产出和提交数量。已知回执与索引矛盾时拒绝回读。未确认终止的残段仅限检查已知部分。
4. 展开「回传计数」核对目标包数、板端提交、主机实收、入队、处理、保存、队列峰值及停止状态。老记录缺少的数据标为「未记录」。没有匹配终止回执时，末尾保持未知。网卡计数需另用离线报告核对。
5. 随后浏览器逐窗核对所涉及的 1 MiB 数据块，每次最多两块，向本机预览接口发送最多 179,456 对（358,912 B）并复核返回摘要。若文件改变，请重选整套文件。此操作不连接设备，也不改变审核和完整性结论。

[网口复测](../design/IQ-07-开发阶段与验收台账.md#2026-12-29-s31-网口丢包复测与全段回放)的示例在 `output/iq-dual-stream-rx/trial-01/stream`，跳到第 135 页可以核对最后一处缺口。这种高碎片记录可直接读原件，超过下述 H5 的连续段数量上限。

### 有缺口的 ESR2 研究包

只处理已经停止写入且受信的本机 `stream` 目录。三件输入为 `status.json`、`index.jsonl`、`samples.iq8`。工具先核对索引、计数、时基和原始字节 SHA-256，再把每个实收区间写成一个 H5 段，由 H5 单独重建索引并与原件逐段核对。

```powershell
$stream = "output/iq-dual-stream/trial-03/stream"
$package = "output/iq-dual-stream/trial-03.h5"
python -m tools.acceptance.iq_stream_h5 $stream
if (-not (Test-Path -LiteralPath $package)) {
    python -m tools.acceptance.iq_stream_h5 $stream --write $package
}
python -m tools.acceptance.iq_stream_h5 $stream --verify $package
```

无选项时仅做内存往返。`--write` 只创建新文件，`--verify` 对照原件核对已有包。仅支持非空、原始数据不超过 64 MiB、最多 128 个连续区间、每个连续区间不超过 32 MiB 的有界记录。过长的流保留原始三件套，不能截头取尾后冒充整轮。此工具不接设备，不执行采样。

用[独立回放](IQ有线验证.md#无设备回放-iq-h5)查看时间轴，可点实收区间、从下拉框选段或按方向键切换。每段波形从段首计时，缺口不补零。首尾未知、模拟数据、未确认停机分别标注。核对通过仅说明文件和原始记录一致。连续性需另查 `complete` 和首尾证据，正式长测仍按 T13 执行。

## 开发版中的分块录制

命令行台架独立于项目库。开发版平台另提供显式选项，录制将写入所用开发库并保留审核记录。只在隔离实例使用经核对的 IQB1 镜像和专用本机清单。

- 在 `--iq-bindings` 登记独立有线 S31，核对两份 ELF 与[试验清单](../../csi_lab/iq_capture_blocks.py)一致。旧长窗版使用 `iq_reset="uart_rts"`。双长度版使用 `iq_reset="software"`，仅限对应的系统复位 CSI 和双长度 IQ 配对。
- 在 `--iq-profiles` 的 S31 条目显式指定 `"readout":"iqb1"` 和 2462000000 Hz。长窗为 `s31-iq8-20m-8257536`，双长度版另可登记 `s31-iq8-20m-179456`。分量顺序和全程静默均保留未标定。选择独立监听、窗内静默、回读后继续。全程静默计划不予放行。观测不使用此试验通道。
- 每次触发前，Hub 持久化本轮请求标识、接收端启动标识和此前各轮释放凭据。若中途退出，`trigger_unconfirmed` 表示触发结果未知。回读每个块时复核会话与授权。整段校验通过、持久提交且从存储复读一致后才允许请求一次 QBSAVE。此处 `release_unconfirmed` 表示释放结果未知。释放和身份确认记录在 `recovery.iqb1`。停止、失权、写入失败或释放结果不确定时停止，保留已核对的字节和诊断，禁止自动复位或重拍。
- 8.9728 ms 和 412.8768 ms 分别为短窗和长窗的采样时间。长窗串口回读约 90 秒，不能把该时长当成下一轮的定时保证。实板结果按镜像配对和长度分别记录在[验收台账](../design/IQ-07-开发阶段与验收台账.md)。

### 离线复核一次开发 Hub 录制

使用 `python -m tools.acceptance.iq_blocks_h5 --hub <单次站次导出的H5>` 检查整个文件。该命令不接触板卡，核验各轮标识、原始字节、缓存释放和回程，列出受影响的轮次与补读索引。索引从 0 开始，单轮最多留存前 64 个补读索引，总数单独记录。报告中 `rx_us` 是板端接收时间，`drain_ms` 是主机收到段头后取完数据的时间，`segment_ms` 还包括该轮准备、归档与释放。三项各列中位数、P95 和最大值。正式统计必须另查未完成及未导出的记录，禁止仅用成功导出的文件计算通过率。

## 失败留证和离线复验

保留本轮私有目录。`reservation.json` 记录开始前身份，`before-recovery.json` 在准备恢复时写入，`result.json` 记录最终判断。进程异常中断时后两者可能缺失。`restored=false`、缺少终止或释放证据、身份变化、复读异常时，先隔离串口，核实板端启动实例、缓存和空闲状态，再按[有线恢复流程](IQ有线验证.md#安装与恢复)处理。禁止盲重发触发或切换命令。一次新的采样无法填补上一轮缺口。

无需连接板卡即可运行故障注入。原生跨语言测试需要可用的 GCC。

```powershell
& $py -B -m pytest -p no:cacheprovider -q tests/test_iq_uart_blocks.py tests/test_iq_uart_blocks_native.py tests/test_iq_blocks_h5.py tests/test_iq_stream_bench.py tests/test_iq_stream_native.py
& $py -m tools.acceptance.iq_stream --simulate --output-dir output/iq-stream-sim-01
```

模拟流故意注入一次重复、一次乱序和一处 672 对的缺失，预期 `complete=false`。模拟输出也需新目录。

### 本轮依据

- 常规 S31 短段 `trial-s31-1-02` 实收 358,912 字节，校验并恢复 CSI。常规 2 Mbaud 连续回读长快照 `trial-s31-2-01` 和 `trial-s31-2-02` 的板端回执均为 8,257,536 对，主机只收到 16,514,970 和 16,514,835 字节。相差 102 和 237 字节，增加主机缓冲仍未解决。两轮均按失败处理。
- 分块替身在同一段注入上述两种短读和末块 CRC 错误，定点补读 3 次后得到完整数据。原生 C 测试生成 1,008 帧，Python 回读逐字节核对。候选镜像 IQB1 和 ESR2 的二进制 SHA-256 前缀分别为 `96b3e82b944ad12d`、`28c50001f9b3ee89`，常规 CSI 为 `3358b832e71a3483`。实际绑定使用完整 ELF 摘要。
- 分块实板 `output/iq-dual-blocks/trial-01` 一次采样后用时约 90.33 秒完成回读和释放。序号 465 和 730 两块均短读，各补读一次。复读 16,515,072 字节，CRC32 为 `13b7782d`，SHA-256 与回执一致。恢复 CSI 时已收到 COMMIT 确认，后续探测报 `MODE_UNSUPPORTED`。观察到新的启动标识，S31 已自行回退到 IQ。经两次一致的 MINFO 核对后人工切回 CSI 成功。**数据校验通过，本轮自动回程未通过**。
- 同轮 `output/iq-dual-blocks/trial-01.h5` 创建后独立复读，8,257,536 对逐字节一致。原始 SHA-256 为 `ea69cddd1830ab83a0fd58c378c525e16bda00c943121709330251987f2028b7`。质检统计 4,526 对触及数值边界，约占 0.0548%，10 处相邻时间窗功率变化达到 12 dB。不能据此判定发生传输丢失。
- 长流实板 `output/iq-dual-stream/trial-01` 请求 1 秒。板端终止回执为 OK，报告发送 29,761 包，主机仅落盘 263 包、176,736 对，最长连续 8.8368 ms。首尾均有缺口，共缺 19,822,656 对，自动恢复报 `MODE_TIMEOUT`。本轮 `complete=false`，禁止将板端已发送数视为主机实收数。
- 同档长流 `trial-02` 已自动恢复 CSI，主机落盘 7,055,328 对，最长连续 203.5824 ms。中途和末尾两处共缺 12,944,064 对，仍为 `complete=false`。
- 同档长流 `trial-03` 增大接收缓冲，并在收到串口终止回执后继续读至 UDP 空闲。主机接收 17,104,416 对，首尾均有数据，仍有 7 处缺口，共缺 2,894,976 对。系统记录为不完整，已自动恢复 CSI。三次单轮不能用于推断持续流可靠性。
- `trial-03` 前后 PC-A 直连网卡单播接收计数为 34,410 → 59,863，丢弃计数为 28,808 → 33,116，接收错误为 0。增量 25,453 + 4,308 等于板端 29,761 包。落盘对数和缺失对数分别等于两个增量乘 672。该轮缺口与网卡丢弃完全对应。网卡参数未更改，后续对照应逐轮记录计数。
- [第四轮网口复测及全段回放](../design/IQ-07-开发阶段与验收台账.md#2026-12-29-s31-网口丢包复测与全段回放)保留逐轮网卡统计和排空证据。持续流仍未通过。
- [分散提交的实测](../design/IQ-07-开发阶段与验收台账.md#2026-12-29-s31-发送间隔对照)在 `output/iq-dual-stream-paced` 单独留存。该候选必须使用自己的配对和绑定清单，执行时显式指定 `--reports output/iq-dual-stream-paced`，不能复用上方旧镜像示例中的绑定。
- 每个候选镜像均需按本页独立保存实机证据，不能把历史 ESP-SDR 流量记录或常规短段的通过结果登记为新能力。
