from experiments.analysis.watch_plots import *
from experiments.analysis.watch_analyze import blocks
import base64
def read(f):
    with (p/f).open(encoding='utf-8-sig') as fp:
        return list(csv.DictReader(fp))
metrics=read('metrics.csv')
checks=read('checks.csv')
split=read('split.csv')
def table(rows,head,fields):
    text='<table><thead><tr>'+''.join('<th>'+col+'</th>' for col in head.split('|'))+'</tr></thead><tbody>'
    for r in rows:
        text+='<tr>'
        for key in fields.split():
            s=r[key]
            if key not in ['port','ch','n','clean','used','crc','drops']:
                s='—' if s in ['','nan'] else f'{float(s):.2f}'
            elif key not in ['port','ch','n','clean']:s=str(int(float(s)))
            text+='<td>'+s+'</td>'
        text+='</tr>'
    return text+'</tbody></table>'
def pic(name):
    return '<img alt="'+name+'" src="data:image/png;base64,'+base64.b64encode((p/(name+'.png')).read_bytes()).decode()+'">'
def F(port,c,key):
    return float(next(r for r in metrics if r['port']==port and int(r['ch'])==c)[key])
def C(port,c,key):
    return float(next(r for r in checks if r['port']==port and int(r['ch'])==c)[key])
def W(port,c,key):
    return float(next(r for r in split if r['port']==port and int(r['ch'])==c)[key])
start=blocks[0]['time'][:19].replace('T',' ')
duration=blocks[-1]['t']+blocks[-1]['ms']/1000
total=sum(b['sent'] for b in blocks)
paired=sum(b['paired'] for b in blocks)
used=sum(int(r['used']) for r in rows if r['port']==ports[0])
html=f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>三信道轮测与 CH11 相位稳定性</title>
<style>
body{{max-width:1050px;margin:32px auto;padding:0 24px 36px;font:16px/1.7 'Microsoft YaHei',sans-serif;color:#182f47}}
h1,h2{{line-height:1.35}} h2{{border-top:1px solid #d3dbe7;padding-top:18px}} small{{color:#466078}}
table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;font-size:14px}}
td,th{{text-align:right;padding:6px;border-bottom:1px solid #dde6ef}}
tr:nth-child(3n){{background:#fff3df}}th{{background:#12324e;color:white}}img{{width:100%;display:block;margin:22px auto}}
b{{color:#07665e}}@media print{{table,img{{break-inside:avoid}}h2{{break-after:avoid}}}}
</style>
<small>ESP32 CSI 实验台　 /　{start}　 /　{duration:.1f} 秒</small>
<h1>三信道轮测与 CH11 相位稳定性</h1>
<p>S31 在 COM8 发射，COM13 近端和 COM9 遮挡端同时接收。HE SU 20 MHz，发包间隔 10 ms。共 {len(blocks)} 段，发送成功 {total:,} 包，两路配对 {paired:,} 包，保留 {used:,} 对。每段约 1.8 秒，换频收尾约 0.2 秒。各信道交错观测。</p>
<h2>01　把固定偏差和时间波动分开</h2>
<p>对每包 242 个有效子载波展开相位，移除常数和线性斜率，取每段的逐频点中位曲线。固定偏差是该曲线与最初 COM13 模板的 RMS 差异。时间波动以本次相同接收端、相同信道的逐频点中位曲线为基准。单位均为度。相邻差比较相邻两次访问同一信道的曲线。</p>
{table(metrics,'接收端|信道|段数|固定偏差中位|波动中位|波动 P95|相邻差中位|段内逐包中位','port ch n fixed_med temporal_med temporal95 step_med within_med')}
{pic('timeline')}
<h2>02　频率选择性与相位变化</h2>
<p>幅度先转为 dB，再逐包减去全带均值。每段幅度与相位分别取中位曲线。相邻两次访问同一信道时，分别计算幅度曲线和相位曲线的 RMS 变化，再计算二者的 Pearson 相关。相关性不能单独辨认传播、干扰和设备误差。</p>
{table(checks,'接收端|信道|幅相变化 r|全带波动 °|去低端后 °|低端幅度 dB|高端幅度 dB','port ch amp_phase_changes whole_dev no_low_dev low_amp high_amp')}
<p>低端、高端分别指 −122 至 −81 和 +81 至 +122 子载波。去低端只用于诊断，删去低端后在剩余子载波上重新拟合常数和斜率。此表的全带对照也对每段中位曲线重新拟合。</p>
{pic('profiles')}
<h2>CH11 的两次波动</h2>
<p>约第 287 和 317 秒，两路的幅度曲线同时出现明显凹陷，位置随接收端和时间改变。相位在凹陷附近快速变化。弱子载波的估计噪声也可能放大变化。图中灰线来自本次 CH11 全程，不是固定模板。</p>
{pic('events')}
{pic('relation')}
<p>独立复核采用间隔 8 个子载波的复数共轭乘积，去掉每包相位增量的圆均值，比较各段相对全程参考的角差。此法无需整带相位展开。比较 local.csv 中整包剔除零值和只屏蔽涉及零值的频点对，可检查筛选偏差。</p>
<h2>03　串口、收包及切换检查</h2>
{table(metrics,'设备|信道|有效对|CRC 错误|板端丢弃|RSSI|噪声底|峰谷差 dB','port ch used crc drops rssi_med noise_med amp_span_med')}
<p>RSSI 为板端报告的 dBm，噪声底按固件原值统计。两者均取各段中位数，不能替代独立频谱测量。仅分析成功配对、格式和信道正确、首字有效、所有有效频点均非零的包。</p>
{table(split,'设备|信道|奇偶差 °|段首 °|段中 °|段尾 °|筛后段数|筛后波动 °','port ch split_deg first_deg mid_deg late_deg clean clean_dev')}
<p>奇偶差为每段按接收顺序分成奇偶两组后的中位曲线 RMS 差。段首、段中和段尾分别比较前 10 包与后续 10 包、第 11–20 包与第 21–30 包、最后两组 10 包。筛后仅保留无 CRC 错误、有效对数至少 165、无满量程码、无相邻有效频点相位差超过 2.8 rad 的段，重新计算波动中位数。</p>
<h2>04　温度、噪声与前一信道</h2>
{table(checks,'设备|信道|接收温度低 °C|高 °C|发射温度低 °C|高 °C|来自 1|来自 6|来自 11','port ch rxT_min rxT_max txT_min txT_max time_dev_from1 time_dev_from6 time_dev_from11')}
<p>末三列按前一信道分组，显示本段时间波动的中位数（°）。温度是每段配置时的芯片读数。轮测没有同一时刻的跨信道样本，也没有独立空口干扰测量，不能将相关性直接归因于某个干扰源。</p>
</html>"""
(p/'report.html').write_text(html.replace('段中 °','第 11–30 包 °'),encoding='utf8')
