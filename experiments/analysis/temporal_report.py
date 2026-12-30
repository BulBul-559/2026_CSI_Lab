"""Generate a stand-alone supplement on temporal changes, from temporal.py tables."""
from experiments.analysis.temporal import *
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4,landscape
from pypdf import PdfReader

def tabledata(name):
    with (OUT/(name+'.csv')).open(encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))

dest=ROOT.parents[1]/'output/pdf'
dest.mkdir(parents=True,exist_ok=True)
out=dest/'CSI-temporal-20261215.pdf'
for n,file in (('reg','msyh.ttc'),('bold','msyhbd.ttc')):
    pdfmetrics.registerFont(TTFont(n,'C:/Windows/Fonts/'+file,subfontIndex=0))
W,H=landscape(A4)
c=canvas.Canvas(str(out),pagesize=(W,H))
c.setTitle('双 C5 静态复测补充报告 | 同一接收机的时间变化')
c.setAuthor('CSI 实验记录')
ink='#142e45'; teal='#006e67'; dim='#4b6477'; grey='#e0e9ef'; white='#ffffff'
def txt(x,y,s,size=10,col=ink,b=False,a=0):
    font='bold' if b else 'reg'
    c.setFont(font,size); c.setFillColor(HexColor(col))
    w=pdfmetrics.stringWidth(s,font,size)
    assert 0<x-w*a and x+w*(1-a)<W-18, s
    c.drawString(x-w*a,H-y,s)
def box(x,y,w,h,col):
    c.setFillColor(HexColor(col)); c.rect(x,H-y-h,w,h,fill=1,stroke=0)
def page(n,title,sub):
    box(0,0,W,5,teal)
    txt(40,30,'CSI    /    工位静态复测补充报告      •      2026.12.15',9,teal,True)
    txt(W-40,30,'单板时间变化   /   S31 发射，C5 接收',9,dim,True,1)
    txt(40,64,title,21,ink,True)
    txt(40,87,sub,10.6,dim)
    box(40,552,W-80,.7,grey)
    txt(40,572,'信道 11   /   2462 MHz   /   L-LTF   /   20 MHz              RX1  板载天线 COM6       RX2  外置天线 COM9',8.5,dim)
    txt(W-40,572,f'{n:02d}   /   03',9,teal,True,1)
def header(y,s):
    box(40,y-11,3.5,13,teal);txt(52,y,s,12,ink,True)
def tbl(y,head,rows,widths,h=24):
    widths=np.array(widths,dtype=float)
    widths*=(W-80)/sum(widths)
    for i,row in enumerate([head]+rows):
        top=y+i*h
        box(40,top,W-80,h,ink if i==0 else ('#eff5f8' if i%2 else '#fafcfd'))
        x=40
        for j,(word,w) in enumerate(zip(row,widths)):
            assert pdfmetrics.stringWidth(word,'bold',9.6)<w-5,word
            txt(x+w/2,top+h*.67,word,9.6,white if i==0 else (teal if j==0 else ink),not i or not j,.5)
            x+=w
def image(name,y,h):
    c.drawImage(str(OUT/name),36,H-y-h,width=W-72,height=h,preserveAspectRatio=True)
def note(y,s):
    txt(40,y,s,9.8,dim)
page(1,'同一块接收板，隔 3 分钟后变化有多大？',
     '三轮各 30 秒，每轮之间停 60 秒。比较同一接收机在不同时间的 CSI，保留两路都收到的 117,860 个探测报文。')
box(40,106,W-80,61,'#e6f5f0')
txt(52,129,'整包相位旋转明显，平均频率响应只出现小幅漂移。',13,teal,True)
txt(52,151,'第一轮到第三轮，RX1 和 RX2 的平均相对幅度曲线分别相差 0.0248 和 0.0151 dB，去趋势后的相位曲线分别相差 0.155° 和 0.108°。',10.4)
header(197,'每个子载波分别取 1 秒均值，再比较不同时间的频率响应曲线')
# Each tone is averaged over that second, without averaging across tones.
d=tabledata('window_lags')
values=[]
for lag in [1,5,10,20,25,90,180]:
    a,b=[r for r in d if int(r['lag_s'])==lag]
    values.append([f'{lag} 秒',a['window_pairs']]+[f'{float(r["amp_db"]):.4f} dB' for r in (a,b)]+
                  [f'{float(r["phase_deg"]):.3f}°' for r in (a,b)])
tbl(211,['时间差','每板窗口对数','RX1 幅度差','RX2 幅度差','RX1 相位差','RX2 相位差'],
    values,[86,119,128,128,124,124],23)
note(415,'时间差 1 至 25 秒只在同一轮内配对。约 90 秒和 180 秒按各轮相同的秒序号配对，未采集的间隔没有插值。表中为所有窗口对和子载波的差值 RMS。')
header(447,'为什么逐包比较时，慢变化很难看见？')
txt(40,470,'单个报文直接相比，间隔从 1 ms 拉长到 180 秒，RX1 的相位差 RMS 从 1.51° 变为 1.51°，RX2 从 1.59° 变为 1.55°。',10.4)
txt(40,490,'逐包波动比分钟尺度的变化大。按秒平均后，轮内相位差仍在 0.04° 至 0.05° 左右，跨轮比较时才增大。',10.4)
note(517,'逐包比较按发送时间戳匹配，误差不超过 0.25 ms。幅度减去每包 52 个子载波的 dB 均值，相位沿频率展开并去掉常数项和一次项。')
note(534,'这里比较的是频率响应形状。上一份报告的 2.35° 衡量双接收机逐包补偿残差，统计对象与平均时间不同。')
c.showPage()
page(2,'每块板分别观察，接收强度和相位转速的变化不同',
    'R1、R2、R3 分别始于 12:08:22、12:09:52 和 12:11:22。第一行用 +5 子载波和各板本地接收时间估算相位旋转率。')
image('timeline.png',99,395)
note(505,'RSSI 的三轮中位数保持在 -33 dBm 和 -24 dBm。按秒均值再等权平均，RX1 首末两轮相差 +0.026 dB，RX2 相差 -0.102 dB。')
note(523,'每轮独立初始化跟踪器，旋转率从第 2 秒开始显示。估计包含收发两端及传播的共同影响，不可单独归因为某块板的晶振变化。')
note(539,'没有独立时钟参考，也没有停发期间的相位观测。三段曲线无法用于恢复跨轮的绝对相位或整周数。')
c.showPage()
page(3,'两块板的变化都集中在中心频率附近',
    '左侧比较频率响应的整体形状，右侧放大同一块板第三轮减去第一轮的差值。两路独立计算，未做板间相减。')
image('profiles.png',95,385)
note(495,'相位变化最大的是 +1 子载波，RX1 为 -0.867°，RX2 为 -0.545°。幅度变化最大的是 -1 子载波，分别为 +0.086 dB 和 +0.065 dB。')
note(514,'保留原来的去趋势结果，仅在统计时排除 ±1 两点，相位差 RMS 从 0.155° 和 0.108° 降到 0.100° 和 0.076°。')
note(533,'相同的变化位置值得检查。两路共用发射机且环境没有受控，当前数据无法把射频链路、信道估计和真实多径各自的贡献分开。')
c.showPage()
c.save()
reader=PdfReader(out)
assert len(reader.pages)==3
for p in reader.pages: assert '单板时间变化' in p.extract_text()
print(out)
