"""Create the December 15 desk experiment report from verified measurements."""
from experiments.analysis.static_summary import *
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4,landscape
from pypdf import PdfReader

rows,gaps=summary()
runs=rows[2:]
old=rows[:2]
dest=BASE/'output/pdf'
dest.mkdir(exist_ok=True,parents=True)
out=dest/'CSI-static-20261215.pdf'
for n,file in (('reg','msyh.ttc'),('bold','msyhbd.ttc')):
    pdfmetrics.registerFont(TTFont(n,'C:/Windows/Fonts/'+file,subfontIndex=0))
W,H=landscape(A4)
c=canvas.Canvas(str(out),pagesize=(W,H))
c.setTitle('双 C5 同包相位漂移 | 工位静态复测报告')
c.setAuthor('CSI 实验记录')
navy='#142e45'; teal='#006e67'; dim='#4b6477'; grey='#e0e9ef'; white='#ffffff'
blue='#245fa4'; amber='#ac4a17'; purple='#6347a6'
def text(x,y,s,size=10,color=navy,b=False,align='left'):
    typ='bold' if b else 'reg'
    c.setFont(typ,size);c.setFillColor(HexColor(color))
    w=pdfmetrics.stringWidth(s,typ,size)
    dx=x-w*{'left':0,'center':.5,'right':1}[align]
    assert dx>0 and dx+w<W, (x,y,s)
    c.drawString(dx,H-y,s)
def box(x,y,w,h,color):
    c.setFillColor(HexColor(color));c.rect(x,H-y-h,w,h,fill=1,stroke=0)
def line(x,y,x2,y2,col=grey,lw=.7):
    c.setLineWidth(lw);c.setStrokeColor(HexColor(col));c.line(x,H-y,x2,H-y2)
def page(num,title,sub):
    box(0,0,W,5,teal)
    text(40,30,'CSI    /    双接收机实验      •      2026.12.15',9,teal,True)
    text(W-40,30,'ESP32-S31     /     ESP32-C5 × 2',9,dim,True,'right')
    text(40,65,title,22,navy,True)
    text(40,89,sub,10.6,dim)
    line(40,554,W-40,554)
    text(40,573,'信道 11   /   2462 MHz   /   L-LTF   /   20 MHz                                      本地时间 UTC+8',8.5,dim)
    text(W-40,573,f'{num:02d}   /   06',9,teal,True,'right')
def table(y,head,body,widths,accent=None,h=25):
    widths=np.array(widths,dtype=float)
    widths*=(W-80)/sum(widths)
    for i,row in enumerate([head]+body):
        top=y+i*h
        box(40,top,W-80,h,navy if i==0 else ('#eff5f8' if i%2 else '#fafcfd'))
        x=40
        for j,(word,width) in enumerate(zip(row,widths)):
            col=white if not i else teal if j==accent else navy
            font='bold' if j==accent or not i or not j else 'reg'
            size=9.7
            assert pdfmetrics.stringWidth(str(word),font,size)<width-6, (word,width)
            text(x+width/2,top+h*.65,str(word),size,col,font=='bold','center')
            x+=width
def headline(y,s):
    box(40,y-11,3.5,13,teal);text(52,y,s,12,navy,True)
def mean(rs,key):
    return float(np.mean([r[key] for r in rs]))
def total(rs,key):
    return sum(r[key] for r in rs)
def pct(rs):
    return 100*total(rs,'paired')/total(rs,'tx')
def note(y,s):
    text(40,y,s,9.5,dim)
def finish():
    c.showPage()

page(1,'双 C5 相位漂移复测  /  三轮静态结果接近',
     '保持桌面天线位置不变，按离席计划复测。每轮广播 30 秒，间隔 60 秒。此前两轮可能受人员移动影响，作为对照。')
for j,(value,caption) in enumerate([
        (f'{mean(runs,"median52"):.2f}°','全频带残差 · 三轮均值'),
        (f'{total(runs,"paired"):,}','三轮同包 CSI 对数'),
        (f'{pct(runs):.2f}%','配对数 / 实际发送数'),
        (f'{total(runs,"scored"):,}','去掉初始化段后计分对数')]):
    x=40+j*193
    box(x,111,182,66,'#e1f3ee' if not j else '#edf3f8')
    text(x+12,141,value,19,teal if not j else navy,True)
    text(x+12,163,caption,9.5,dim)
headline(208,'三轮复测与先前两轮的对照')
table(223,['批次','开始时间','配对数','配对率','配对 / 秒','+5 单路跟踪','全频带残差','+5 残差 P95'],
      [[r['run'],r['start'] or '先前对照',f'{r["paired"]:,}',f'{r["paired_pct"]:.2f}%',f'{r["hz"]:,.1f}',
        f'{r["pll"]:.2f}°',f'{r["median52"]:.3f}°',f'{r["p95_5"]:.2f}°'] for r in rows],
      [58,97,86,87,90,112,112,117],6,h=24)
note(385,'全频带残差取 52 个有效子载波各自 RMS 的中位数，再对各轮等权平均。+5 指子载波索引，P95 为多子载波补偿后绝对残差的第 95 百分位。')
headline(419,'离席后，残差略降，配对率升高')
text(40,444,f'对照两轮的全频带残差均值为 {mean(old,"median52"):.3f}°，复测为 {mean(runs,"median52"):.3f}°，降低 {mean(old,"median52")-mean(runs,"median52"):.3f}°（约 {100*(1-mean(runs,"median52")/mean(old,"median52")):.1f}%）。三轮复测的极差为 {np.ptp([r["median52"] for r in runs]):.3f}°。',10.8)
text(40,466,f'合并配对率从 {pct(old):.2f}% 升至 {pct(runs):.2f}%，上升 {pct(runs)-pct(old):.2f} 个百分点。发包数量和无线环境也在变化，这组对照无法单独判定人员移动的影响。',10.8)
box(40,488,W-80,45,'#e7f5f1')
text(53,507,'适用范围',10.5,teal,True)
text(123,507,'可把约 2.35° 作为本次桌面布置和算法下的静态残差基线。',10.5,navy,True)
text(123,524,'未使用外部相位基准，无法由此推断绝对相位、到达角精度或人体运动信号的保留程度。',9.7,dim)
finish()

def chart(x,y,w,h,limits,ticks,lines,xticks,unit):
    lo,hi,low,high=limits
    X=lambda n: x+(n-lo)/(hi-lo)*w
    Y=lambda v: y+h-(v-low)/(high-low)*h
    box(x,y,w,h,'#f5f8fa')
    for val in ticks:
        line(x,Y(val),x+w,Y(val))
        text(x-8,Y(val)+3,f'{val:g}',8.8,dim,False,'right')
    for val in xticks:
        text(X(val),y+h+14,str(val),8.7,dim,False,'center')
    text(x+w/2,y+h+31,unit,9.2,dim,False,'center')
    for xs,ys,color in lines:
        c.setLineWidth(1.6);c.setStrokeColor(HexColor(color))
        p=c.beginPath()
        for i,(a,v) in enumerate(zip(xs,ys)):
            assert low<=v<=high, v
            (p.lineTo if i else p.moveTo)(X(a),H-Y(v))
        c.drawPath(p)
def legend(y,labels,colors):
    for (x,label),co in zip(labels,colors):
        line(x,y-3,x+17,y-3,co,2.2)
        text(x+23,y,label,9.2,dim)
page(2,'相对旋转率在变化，持续跟踪可以压低残差',
     '曲线取自每轮通过 CRC 校验的同包数据。旋转率以 RX1 接收时间戳估算，正负号对应 RX1 相位减去 RX2 相位。')
headline(123,'01    +5 子载波的等效旋转率（Hz）')
colors=[blue,teal,amber]
legend(123,[(594,'R1'),(656,'R2'),(718,'R3')],colors)
lines=[]
for f,color in zip(PATHS[2:],colors):
    p=np.load(f/'phases.npz')
    t=p['time_s']
    b=np.arange(1,30,.25)
    vals=[np.median(p['rate_hz'][(t>=s)&(t<s+.25)]) for s in b]
    lines.append((b+.125,vals,color))
chart(92,141,690,118,(1,30,-3000,-2750),[-3000,-2950,-2900,-2850,-2800,-2750],lines,[1,5,10,15,20,25,30],'每轮相对时间（秒）  /  每 250 ms 取中位数')
headline(331,'02    各子载波的相位 RMS（度）')
legend(331,[(374,'仅跟踪 +5'),(492,'再补偿斜率'),(625,'对称多子载波与斜率补偿')],[amber,purple,teal])
lines=[]
results=[json.loads((f/'phase.json').read_text()) for f in PATHS[2:]]
for key,color in zip(('tones_after_static_calibration','slope_crosscheck','balanced_crosscheck'),(amber,purple,teal)):
    for side in (range(-26,0),range(1,27)):
        lines.append((side,[np.mean([p[key][str(k)]['rms_deg'] for p in results]) for k in side],color))
chart(92,350,690,119,(-26,26,0,33),[0,5,10,15,20,25,30],lines,[-26,-20,-15,-10,-5,0,5,10,15,20,26],'子载波索引  /  每个点取三轮 RMS 的算术均值，中心直流槽留空')
note(522,'单靠 +5 子载波跟踪，频带边缘残差约 30°。对称多子载波跟踪与斜率补偿结合后，三轮全部子载波的 RMS 介于 2.22° 和 2.68° 之间。')
note(539,'斜率补偿利用当前包的其他子载波，可能同时削弱真实时延变化。每轮独立初始化，两次间隔期间并未持续测量相位。')
finish()

page(3,'采集质量与验证方法','S31（COM8）发射，板载天线 C5（COM6）和外置天线 C5（COM9）接收。三轮沿用相同固件与天线位置。')
headline(122,'无线接收与回传')
table(136,['轮次','实际发送','RX1 收到','RX2 收到','计分对数','最长配对间隔','CRC 错误 1 / 2','新增丢弃 1 / 2'],
      [[r['run'],f'{r["tx"]:,}',f'{r["rx1"]:,}',f'{r["rx2"]:,}',f'{r["scored"]:,}',f'{r["max_gap_ms"]:.2f} ms',f'{r["crc1"]} / {r["crc2"]}',f'{r["drops1"]} / {r["drops2"]}'] for r in runs],[55,85,85,85,85,110,115,110],4,h=23)
note(247,'ESP-NOW 广播负载 48 字节，速率 24 Mbps，定时周期 0.5 ms。按发射序号和时间戳配对。两路配对包 RSSI 中位数均为 -33 和 -24 dBm。')
note(265,'CRC 错误记录已剔除。配对间隔按 RX1 硬件时间戳计算。相邻轮末包至下一轮首包的发送时间戳相差 60.017 秒和 60.016 秒。')
headline(296,'同一套参数下的补偿对比')
table(311,['轮次','原始差 +5','固定频偏 +5','动态跟踪 +5','全带同一旋转','再去斜率','对称多子载波','最差 1 秒 +5'],
    [[r['run']]+[f'{r[k]:.2f}°' for k in ('raw','fixed','pll','common','slope','median52','worst_second_5')] for r in runs],
    [48,86,100,99,106,85,114,102],6,h=22)
note(414,'全带三列为各子载波 RMS 的中位数。最后一列取多子载波补偿后 +5 的 25 个非重叠 1 秒窗口中最高 RMS。均使用 ±180° 主值角。')
for i,(label,s) in enumerate([
    ('初始化','前 1 秒搜索粗频偏，第 1 至 5 秒估计各子载波静态偏移。后 25 秒计分，保留所有有效配对包。'),
    ('动态跟踪','二阶软件锁相环的时间常数固定为 12 ms。按实际接收间隔预测当前包的相位，计分后再更新环路。'),
    ('交叉验证','用奇数子载波跟踪旋转、拟合当前包斜率，再验证偶数子载波，反向重复。两组均覆盖正负频率。'),
    ('解释边界','前两轮用于探索参数，后三轮按同一流程复测。没有记录工位人员轨迹或信道占用，无法作出因果或显著性判断。')]):
    text(40,443+25*i,label,10.3,teal,True)
    text(114,443+25*i,s,10.1)
finish()
for i,(r,f) in enumerate(zip(runs,PATHS[2:]),1):
    page(3+i,f'R{i}   /   {r["start"]}     同包相位与补偿残差',
         f'第 +5 子载波   •   {r["paired"]:,} 对配对报文   •   {r["scored"]:,} 对参与计分   •   单子载波 RMS {r["pll"]:.2f}°   •   多子载波 RMS {r["rms5"]:.2f}°   •   多子载波绝对残差 P95 为 {r["p95_5"]:.2f}°')
    c.drawImage(str(f/'static-panel.png'),39,H-512,width=W-78,height=407,preserveAspectRatio=True)
    note(533,f'红点标出验证段内绝对残差最大值。单子载波预测为 {r["pll_max"]:.2f}°，多子载波补偿为 {r["max5"]:.2f}°。两行纵轴范围不同，右侧放大图只显示起始 50 ms。')
    finish()
c.save()
pdf=PdfReader(out)
assert len(pdf.pages)==6
for p in pdf.pages:
    assert '双接收机实验' in p.extract_text()
print(out)
