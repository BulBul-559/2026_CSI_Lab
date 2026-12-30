"""Create figures for the 15 December static run."""
from experiments.analysis.phase_plot import plt, style, np, Path, DIM, INK
out=Path("runs/thermal-1215/results")
def read(name):
    return np.genfromtxt(out/(name+'.csv'),names=True,delimiter=',',encoding='utf-8-sig',dtype=None)
d=read('seconds')
t=d['second']+.5
blue,red,tx='#1266b0','#bd521c','#008178'
def panel(a,title):
    style(a)
    a.set_title(title,weight='bold',loc='left',color=INK,fontsize=12,pad=9)
def save(fig,name):
    fig.savefig(out/(name+'.png'),dpi=175,facecolor='white')
    plt.close(fig)

fig,ax=plt.subplots(2,1,figsize=(13,5),sharex=True)
fig.subplots_adjust(left=.065,right=.977,top=.91,bottom=.115,hspace=.38)
for a in ax:
    a.set_xlim(0,600)
    a.axvspan(240,420,color=tx,alpha=.10)
    a.set_xticks(np.arange(0,601,60))
panel(ax[0],'片上温度读数（°C）')
panel(ax[1],'相对首 30 秒的旋转速率变化（Hz）')
for key,label,color in [('tx','S31',tx),('rx1','C5 板载',blue),('rx2','C5 外置',red)]:
    ax[0].plot(t,d[key+'_C'],lw=1.45,label=label,color=color)
    if key!='tx':
        y=d[key+'_rate']
        ax[1].plot(t,y-y[:30].mean(),lw=1.65,color=color)
ax[0].legend(loc='lower left',bbox_to_anchor=(.60,1.003),frameon=False,ncol=3)
ax[0].text(330,34.45,'三路读数均未变化',ha='center',color=tx,weight='bold')
ax[0].set_yticks([33,34,35,36,37])
ax[1].set_xlabel('采集时间（秒）')
save(fig,'temperature')

fig,ax=plt.subplots(1,2,figsize=(13,3.6))
fig.subplots_adjust(left=.065,right=.976,bottom=.17,top=.85,wspace=.21)
for a,title in zip(ax,['去均值后的慢变化自相关','相隔两帧的相位差 RMS（度，1 秒平均）']):
    panel(a,title)
    a.set_xlim(0,300)
    a.set_xticks(np.arange(0,301,60))
    a.set_xlabel('时间间隔（秒）')
ax[0].axhline(.5,color=DIM,ls='--',lw=1)
ax[0].axhline(0,color=DIM,lw=.7)
for key,label,color in [('rx1','板载',blue),('rx2','外置',red)]:
    a=read(key+'_acf')
    ax[0].plot(a['lag_s'],a['centered'],color=color,lw=2,label=label)
    ax[1].plot(a['lag_s'],a['diff_phase_deg'],color=color,lw=2,label=label)
    k=next(i for i,x in enumerate(a['centered']) if x<.5)
    ax[0].scatter([k],[a['centered'][k]],color=color,s=35,zorder=5)
    ax[0].text(k+(4 if key=='rx1' else -4),.58 if key=='rx1' else .32,f'{k} s',color=color,ha='left' if key=='rx1' else 'right',weight='bold')
ax[0].legend(loc='lower left',frameon=False)
ax[1].legend(loc='upper left',frameon=False)
save(fig,'acf')

fig,ax=plt.subplots(1,2,figsize=(13,3.15))
fig.subplots_adjust(left=.059,right=.97,bottom=.205,top=.85,wspace=.195)
for a,title in zip(ax,['原始复 CSI 的相关模值','校正后的频响形状相关（实部）']):
    panel(a,title)
    a.set_xscale('log')
    a.set_xticks([.5,1,5,10,50,100,500,1000],['0.5','1','5','10','50','100','500','1000'])
    a.set_xlabel('配对时间间隔（毫秒，对数轴）')
p=read('packet_acf')
for key,label,color in [('rx1','板载',blue),('rx2','外置',red)]:
    v=p[p['rx']==key]
    for a,k in zip(ax,['raw_abs','profile']):
        a.plot(v['lag_ms'],v[k],color=color,marker='o',ms=4,lw=1.8,label=label)
ax[0].legend(frameon=False)
ax[1].set_ylim(.9988,1)
ax[1].ticklabel_format(style='plain',useOffset=False,axis='y')
save(fig,'packets')
