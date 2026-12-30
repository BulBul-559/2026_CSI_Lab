from experiments.analysis.phase_plot import plt,np,Path,style
import csv,json,sys
from itertools import combinations
p=Path(sys.argv[1])
meta=json.loads((p/'summary.json').read_text())
chs=[1,6,11]
ports=['COM13','COM9']
k=np.arange(-122,123)
v=abs(k)>1
k=k[v]
x=k/128
curves={}
def rms(z):return np.sqrt(np.mean(z**2,axis=-1))
with open(p/'curves.csv','w',newline='') as f:
    w=csv.writer(f)
    w.writerow('channel,port,k,MHz,normalized,median_deg,r1_deg,r2_deg,r3_deg'.split(','))
    for c in chs:
        rounds=[]
        rss=[]
        for r in range(1,4):
            d=np.load(p/f'r{r}-{c}.npz')
            q=d['qi']
            assert q.shape[2]==245
            h=(q[...,1]+1j*q[...,0])[...,v]
            ok=(h!=0).all(axis=(0,2))
            print(c,r,ok.sum(),len(ok),np.unique(d['secondary']))
            a=np.unwrap(np.angle(h[:,ok]),axis=-1)
            z=np.rad2deg(a-a.mean(-1,keepdims=True)-(a@k/(k@k))[...,None]*k)
            rounds.append(z)
            rss.append(d['rssi'][:,ok])
        med=np.array([np.median(z,axis=1) for z in rounds])
        y=np.median(np.concatenate(rounds,axis=1),axis=1)
        curves[c]=y,med
        print('sent',sum(a['sent'] for a in meta if a['channel']==c),'RSSI',np.median(np.concatenate(rss,axis=1),axis=1),'repeat',np.max([rms(a-b) for a,b in combinations(med,2)],0),'extrema',y.min(1),y.max(1))
        for i,port in enumerate(ports):
            for row in zip(k,2407+5*c+x*10,x,y[i],*med[:,i]):w.writerow([c,port,*row])
with open(p/'metrics.csv','w',newline='') as f:
    w=csv.writer(f)
    w.writerow(['port','ch1','ch2','pearson','rms_deg'])
    for i,port in enumerate(ports):
        for a,b in combinations(chs,2):
            u,t=curves[a][0][i],curves[b][0][i]
            stats=[port,a,b,np.corrcoef(u,t)[0,1],rms(u-t)]
            print(*stats)
            w.writerow(stats)
limit=5*np.ceil(max(np.max(abs(m)) for y,m in curves.values())/5)
for norm,name in enumerate(['actual','normalized']):
    fig,axes=plt.subplots(2,1,figsize=(11,6.6),sharex=True,sharey=True)
    fig.suptitle('HE SU 20 MHz   /   '+['实际射频频率','归一化频率'][norm]+'下的相位残差',fontsize=17,y=.985)
    for i,ax in enumerate(axes):
        style(ax)
        ax.set_title(['COM13   近端，距 S31 约 10 cm','COM9   遮挡端'][i],loc='left')
        ax.axhline(0,color='#8c9dad',lw=.8)
        ax.set_ylim(-limit,limit)
        for c,col,ls in zip(chs,['#0069ac','#e36416','#008669'],['-','--','-.']):
            fc=2407+5*c
            y,m=curves[c]
            freq=x if norm else fc+x*10
            if not norm or c==1:ax.axvline(0 if norm else fc,color='#738697',ls=':',lw=1)
            for s in (x<0,x>0):
                ax.fill_between(freq[s],m[:,i].min(0)[s],m[:,i].max(0)[s],color=col,alpha=.22)
                ax.plot(freq[s],y[i,s],ls if norm else '-',color=col,lw=2,label=f'CH {c}   ·   {fc} MHz' if s[0] else None)
        ax.set_ylabel('相位残差 (°)')
        ax.set_xlim((-1,1) if norm else (2401,2473))
    if not norm:axes[-1].set_xticks([2402,2412,2422,2427,2437,2447,2452,2462,2472])
    axes[-1].set_xlabel(['子载波频率 (MHz)','（子载波频率 − 信道中心频率） / 10 MHz'][norm])
    fig.legend(*axes[0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.94),ncol=3,frameon=False)
    fig.text(.5,.02,'逐包去常数和线性斜率   /   曲线为逐频点中位数   /   阴影为三轮中位数范围   /   中心空载波留白',ha='center',fontsize=10)
    fig.subplots_adjust(top=.835,bottom=.15,hspace=.24,left=.09,right=.965)
    fig.savefig(p/(name+'.png'),dpi=155)
    plt.close(fig)
