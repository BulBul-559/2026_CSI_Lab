"""Plots of the dual-receiver phase measurements."""
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib import font_manager
import numpy as np
import json
from pathlib import Path

font = Path("C:/Windows/Fonts/msyh.ttc")
if font.exists():
    font_manager.fontManager.addfont(str(font))
    plt.rcParams["font.family"] = font_manager.FontProperties(fname=str(font)).get_name()
INK, DIM = "#142d43", "#4b6479"
COLORS = ["#1865b5", "#6553ba", "#c26020", "#00837e"]
plt.rcParams.update({"font.size":11, "text.color":INK, "axes.labelcolor":DIM,
                     "xtick.color":DIM,"ytick.color":DIM, "axes.unicode_minus":False,
                     "pdf.fonttype":42})


def style(ax):
    ax.set_facecolor("#f4f7fa")
    ax.set_axisbelow(True)
    ax.grid(True, color="#d7e1eb", linewidth=.65)
    ax.tick_params(length=0, pad=6, labelsize=10)
    for spine in ax.spines.values():
        spine.set_visible(False)


def draw(folder, t, phases, rate, report):
    cap = json.loads((folder/"capture.json").read_text())
    start, stop = report["test_from_s"], cap["seconds"]
    test = t >= start
    zoom = (t>=start) & (t<start+.05)
    e = report["predicted"]
    fig, axes = plt.subplots(4,2,figsize=(14,10.8),gridspec_kw={"width_ratios":[1.55,1]})
    fig.subplots_adjust(left=.082,right=.968,top=.825,bottom=.11,wspace=.12,hspace=.56)
    fig.text(.046,.948,"双 C5 同包相位漂移与软件补偿",size=22,weight="bold")
    fig.text(.047,.91,f'S31 广播   /   信道 11 · 2462 MHz   /   L-LTF 子载波 {report["tone"]:+d}   /   {cap["paired"]:,} 对报文   /   前 5 秒用于初始化',color=DIM,size=12)
    fig.text(.082,.863,f'验证段全景    {start:.0f}–{stop:.0f} 秒   ·   {int(test.sum()):,} 对',size=13,weight='bold')
    fig.text(axes[0,1].get_position().x0,.863,f'放大起始 50 ms   ·   {int(zoom.sum())} 对',size=13,weight='bold')
    titles = ['RX1 原始相位    /    板载天线 · COM6','RX2 原始相位    /    外置天线 · COM9',
              '原始相位差    /    RX1 − RX2','动态补偿后    /    实测相位差 − 历史预测值']
    for i,(curve,color) in enumerate(zip(phases,COLORS)):
        left,right = axes[i]
        for ax in (left,right):
            style(ax)
            lim = 180 if i<3 else 45
            ax.set_ylim(-lim,lim)
            ticks = [-180,-90,0,90,180] if i<3 else [-40,-20,0,20,40]
            ax.set_yticks(ticks,labels=[str(x)+'°' for x in ticks])
            if i==3:
                ax.axhspan(-e["p95_abs_deg"],e["p95_abs_deg"],color="#98dfcc",alpha=.42)
            ax.axhline(0,color="#91aab7",lw=.8)
        left.scatter(t[test],curve[test],s=1.5 if i<3 else 1.9,alpha=.25 if i<3 else .26,
                     c=color,linewidths=0,rasterized=True)
        left.set_xlim(start,stop)
        left.set_xticks(np.arange(start,stop+1,5))
        right.scatter((t[zoom]-start)*1000,curve[zoom],s=15,c=color,linewidths=0)
        right.set_xlim(0,50)
        left.set_title(f'0{i+1}   {titles[i]}',loc='left',color=color,fontsize=12,pad=7,weight="bold")
        if i==3:
            right.set_title(f'RMS  {e["rms_deg"]:.2f}°      |      95% 在 ±{e["p95_abs_deg"]:.2f}° 内',loc='left',fontsize=11,color=color,pad=7)
            left.set_xlabel('距首个配对报文的时间（s）')
            right.set_xlabel(f'相对第 {start:.0f} 秒的时间（ms）')
    fig.text(.047,.025,'每个点代表一对报文。前三行显示主值相位（±180°），第四行放大至 ±45°。绿色带为绝对残差的第 95 百分位范围。',color=DIM,fontsize=10.5)
    fig.savefig(folder/'four_phases.png',dpi=155)
    fig.savefig(folder/'four_phases.pdf',dpi=155)
    plt.close(fig)

    fig, (ax,bx) = plt.subplots(2,1,figsize=(12,7.5))
    fig.subplots_adjust(left=.1,right=.965,top=.823,bottom=.14,hspace=.65)
    fig.text(.062,.929,'持续跟踪频偏后，频带边缘还剩多少漂移？',size=19,weight='bold')
    fig.text(.063,.883,'上图为 +5 子载波的相位差旋转率估计，下图为各子载波扣除初始静态偏移后的验证结果。',color=DIM)
    style(ax)
    style(bx)
    ax.set_title('01   双接收机相对旋转率',loc="left",weight='bold',size=12)
    ix = (t>=1)
    ax.scatter(t[ix],rate[ix],s=1.0,alpha=.12,color=COLORS[0],rasterized=True)
    blocks = np.arange(1,stop,.25)
    med = np.array([np.median(rate[(t>=s)&(t<s+.25)]) for s in blocks])
    ax.plot(blocks+.125,med,color=INK,lw=1.7,label="每 250 ms 中位数")
    ax.set_xlim(1,stop)
    ax.axvspan(1,start,color="#567c8b",alpha=.11)
    ax.set_ylabel("估计旋转率（Hz）")
    ax.set_xlabel("时间（s）")
    ax.legend(loc="upper left",frameon=False)
    bx.set_title('02   52 个有效子载波的相位残差',loc="left",weight='bold',size=12)
    for label,key,color in [('仅跟踪 +5 子载波旋转','tones_after_static_calibration',COLORS[2]),
                            ('再逐包补偿斜率','slope_crosscheck',COLORS[1]),
                            ('对称多子载波跟踪 + 斜率补偿','balanced_crosscheck',COLORS[3])]:
        for side in (range(-26,0),range(1,27)):
            bx.plot(side,[report[key][str(s)]["rms_deg"] for s in side],color=color,marker="o",ms=3.5,lw=1.6,label=label if side.start==1 else None)
    bx.set_xticks([-26,-20,-15,-10,-5,0,5,10,15,20,26])
    bx.set_xlim(-26.5,26.5)
    bx.set_ylim(bottom=0)
    bx.set_ylabel('RMS（度）')
    bx.set_xlabel('子载波索引')
    bx.legend(loc='upper center',frameon=False)
    fig.text(.062,.028,'斜率由同一包的另一组子载波估计，奇偶交叉验证。该方法会同时削弱真实传播时延的变化。',color=DIM,fontsize=10.5)
    fig.savefig(folder/'band.png',dpi=145)
    plt.close(fig)
