from experiments.analysis.temporal import *
from experiments.analysis.phase_plot import plt, style, DIM, INK
from matplotlib.ticker import FormatStrFormatter
from matplotlib.lines import Line2D

BLUE, GREEN = '#215d9e','#007d71'
sec=[np.load(OUT/f'rx{i}.npz')['seconds'] for i in [1,2]]
colors=[BLUE,GREEN]
labels=['RX1  板载天线','RX2  外置天线']
def legend(fig,cs,ls,y):
    fig.legend([Line2D([],[],lw=2.3,color=c) for c in cs],ls,frameon=False,ncol=len(cs),
               loc='upper center',bbox_to_anchor=(.5,y),fontsize=11)

fig,axes=plt.subplots(3,2,figsize=(13.6,7),sharex=True)
fig.subplots_adjust(left=.086,right=.982,top=.88,bottom=.134,hspace=.24,wspace=.21)
for j,(s,color) in enumerate(zip(sec,colors)):
    for i,(col,unit) in enumerate([(3,'旋转率（Hz）'),(0,'RSSI（dBm）'),(82,'+1 相位变化（度）')]):
        ax=axes[i,j]
        style(ax)
        if i==0:
            ax.set_title(labels[j],color=color,weight='bold',size=14,pad=23)
        for start,v in zip([0,90,180],s):
            values=v[:,col]
            if i==2: values=values-s[0,:,col].mean()
            x=np.arange(30)+.5+start
            ax.plot(x,values,color=color,lw=1.6)
            if i==0:
                ax.text(start+15,1.042,'R'+str(1+start//90),transform=ax.get_xaxis_transform(),ha='center',color=DIM,size=10)
        for x in [30,120]:
            ax.axvspan(x,x+60,facecolor='#e2e8ef',alpha=.76)
            if i==1: ax.text(x+30,.48,'未采集',transform=ax.get_xaxis_transform(),ha='center',color='#657c91',fontsize=10)
        if i==1:
            base=np.round(np.mean(s[:,:,0]),1)
            ax.set_ylim(base-.39,base+.39)
            ax.yaxis.set_major_formatter(FormatStrFormatter('%.1f'))
        if i==2:
            ax.axhline(0,color='#889ebb',lw=.65,ls='--')
            ax.set_ylim(-1.13,.41)
            ax.set_xlabel('距首轮开始的时间（秒）',fontsize=11)
        ax.set_ylabel(unit,fontsize=10)
        ax.set_xlim(0,210)
        ax.set_xticks([0,30,90,120,180,210])
fig.text(.086,.016,'每点取 1 秒平均。相位变化以本板首轮 +1 子载波的均值为基准，已去除逐包公共相位和线性斜率。两块板的旋转率和 RSSI 纵轴分别标定。',size=10,color=DIM)
fig.savefig(OUT/'timeline.png',dpi=155)
plt.close(fig)

fig,axes=plt.subplots(2,2,figsize=(13.6,6.8))
fig.subplots_adjust(left=.083,right=.977,top=.80,bottom=.147,wspace=.185,hspace=.59)
legend(fig,colors,labels,.965)
for i,unit in enumerate(['dB','°']):
    left,right=axes[i]
    for ax in (left,right):
        style(ax)
        ax.axhline(0,color='#8294a6',lw=.7)
        ax.set_xticks([-26,-20,-15,-10,-5,0,5,10,15,20,26])
        ax.set_xlim(-27,27)
        ax.set_ylabel(f'{"相对幅度" if not i else "相位残差"}（{unit}）',size=11)
    name='幅度' if not i else '相位'
    left.set_title('三轮平均的'+name+'曲线',loc='left',size=13,pad=12,weight='bold')
    right.set_title('第三轮减第一轮，'+name+'变化',loc='left',size=13,pad=12,weight='bold')
    for j,(s,c) in enumerate(zip(sec,colors)):
        v=s[:,:,4+i*52:56+i*52].mean(1)
        d=v[2]-v[0]
        for side in (K<0,K>0):
            left.plot(K[side],v.mean(0)[side],color=c,lw=1.7,marker='.',ms=4)
            right.plot(K[side],d[side],color=c,lw=1.5,marker='.',ms=4)
        idx=abs(d).argmax()
        right.scatter(K[idx],d[idx],color=c,s=22,zorder=5)
        right.annotate(f'{d[idx]:+.3f}{unit}',xy=(K[idx],d[idx]),xytext=((-10 if not j else 13),(-1 if not i else 3)),textcoords='offset points',ha='right' if not j else 'left',color=c,fontsize=10,weight='bold')
    right.set_ylim((-.06,.112) if i==0 else (-1.03,.45))
    if i:
        for ax in axes[i]:ax.set_xlabel('子载波索引',size=11)
fig.text(.083,.018,'每轮先对 30 个一秒窗口等权平均。相位已去除逐包公共偏移和频率方向的线性项。中心直流槽没有有效 CSI，左右两侧分开绘制。',size=10,color=DIM)
fig.savefig(OUT/'profiles.png',dpi=155)
plt.close(fig)
