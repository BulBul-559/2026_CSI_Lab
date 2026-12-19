# 2026-12-15 工位静态实验

从 projects/CSI_Lab 或解压后的目录运行。原始数据在 runs/thermal-1215，正式统计在 results，未使用预览或试采。复算只需 Python 3 和 NumPy，无需连接串口。以下命令会更新同名分析文件。

~~~powershell
$env:OPENBLAS_NUM_THREADS=1
python thermal_metrics.py runs/thermal-1215
python thermal_check.py runs/thermal-1215
python thermal_short.py runs/thermal-1215
python thermal_verify.py runs/thermal-1215
~~~

绘图另需 matplotlib 和 Windows 微软雅黑，运行 python thermal_plots.py。报告使用 reportlab 和 pypdf，运行 python thermal_report.py。报告解读和对照区间仅针对这一次实验。thermal_capture.py 是另外的硬件采集程序，不参与复算。

- session.json 保存收发计数和 PC 时钟。tx.jsonl 保存 S31 查询回执。rx1.txt 和 rx2.txt 保存 C5 板载和外置接收机状态。温度 mc 单位为千分之一摄氏度，实际读数分档约 1 °C。发送端 us 为本机微秒，接收端状态 us 为最近探测包携带的发送时间，温度用于秒级比较。
- rx1.bin 和 rx2.bin 是串口通过 CRC 的 132 字节小端记录。字段见 thermal_metrics.WIRE。以首条发射状态的 us 为起点，每路首包比起点早 293 微秒，保存在原始文件但不进入 600 秒窗。metrics.json 的 paired 对应整个原始文件，窗口内少一对。
- seconds.csv 每行一秒。rate 为 +5 子载波等效旋转速率（Hz），slope 为每个子载波间隔的度数，phase_change 和 amp_change 是相对首 30 秒平均曲线的 RMS 偏离，单位为度和 dB。rx*_profiles.npz 含 600×52 复矩阵 cfr 与子载波索引 k。
- rx*_acf.csv 为平均后 0–300 秒自相关。packet_acf.csv 为逐包 0.5–1000 ms 的抽样结果。profile 保留校正后静态形状，centered 再扣除各子载波的全程均值。raw_abs 是未校正复内积归一化后取模。不同平均尺度不能混用。
- temperature_corr.csv 与 segments.csv 为 Pearson 相关。空白表示读数恒定导致无定义。按不重叠 10 秒平均再作相邻差分，不足 10 秒的尾段舍弃。未进行因果推断。paired_check.csv 只选同包复算。verification.csv 用每隔 30 秒的一秒数据独立复查旋转速率。
