from experiments.analysis.phase_plot import plt,np,Path,style
import csv
from itertools import combinations
p=Path('runs/phy1217')
names={0:'Legacy 20',1:'HT20',4:'HE SU 20',2:'HT40'}
grids={}
def get(q,m):
    k=np.arange(q.shape[-2])-q.shape[-2]//2
    v=abs(k)>int(m in (4,2))
    k=k[v]
    df=k*(.078125 if m==4 else .3125)
    grids[m]=(df+(2452 if m==2 else 2462),df/(20 if m==2 else 10))
    h=(q[...,1]+1j*q[...,0])[...,v]
    good=(h!=0).all(axis=(0,2))
    if not good.all():print('excluded',m,(~good).sum())
    a=np.unwrap(np.angle(h[:,good]),axis=-1)
    return np.rad2deg(a-a.mean(-1,keepdims=True)-(a@k/(k@k))[...,None]*k)
curves={}
for m in names:
    ds=[np.load(p/f'r{i}-{m}.npz') for i in range(1,4)]
    r=[get(d['qi'],m) for d in ds]
    old=[np.load(f'runs/modes4/11-2-{i}-{m}-{int(m==0)}.npz') for i in range(2)]
    ids=[dict(zip(zip(d['seq'],d['us']),range(len(d['seq'])))) for d in old]
    keys=sorted(ids[0].keys() & ids[1].keys())
    o=get(np.stack([d['qi'][[idx[k] for k in keys]] for d,idx in zip(old,ids)]),m)
    med=np.array([np.median(x,axis=1) for x in r])
    y=np.median(np.concatenate(r,axis=1),axis=1)
    curves[m]=np.concatenate((y,np.median(o,axis=1))),med
    print(names[m],len(keys),np.median(np.concatenate([d['rssi'] for d in ds],axis=1),axis=1),np.round([y.min(1),y.max(1)],1),'repeat max RMS',np.max([np.mean((a-b)**2,axis=1)**.5 for a,b in combinations(med,2)],0))
    print('old v new B',np.corrcoef(curves[m][0][[1,3]])[0,1])
with open(p/'curves.csv','w',newline='') as f:
    w=csv.writer(f)
    w.writerow(['mode','MHz','normalized','COM13_deg','COM9_deg','old_COM6_deg','old_COM9_deg']+[f'r{i}_{c}' for i in range(1,4) for c in ['COM13','COM9']])
    for m,(y,med) in curves.items():
        for row in zip(*grids[m],*y,*med.reshape(6,-1)):w.writerow([names[m],*row])
with open(p/'metrics.csv','w',newline='') as f:
    w=csv.writer(f)
    w.writerow(['mode1','mode2','axis','n','port','pearson','rms_deg'])
    for a,b in combinations(names,2):
        for j in range(2):
            x,u,v=np.intersect1d(grids[a][j],grids[b][j],return_indices=True)
            X=np.c_[np.ones_like(x),x-x.mean()]
            vals=[]
            for i,c in enumerate(['COM13','COM9','old_COM6','old_COM9']):
                z=np.c_[curves[a][0][i,u],curves[b][0][i,v]]
                z-=X@np.linalg.lstsq(X,z,rcond=None)[0]
                stats=np.corrcoef(z.T)[0,1],np.mean(np.diff(z,axis=1)**2)**.5
                vals.extend(stats)
                w.writerow([names[a],names[b],['MHz','normalized'][j],len(x),c,*stats])
            print(a,b,j,len(x),np.round(vals,3))
def plot(j,old=False):
    fig,axes=plt.subplots(2,1,figsize=(11,6.8),sharex=True,sharey=True)
    title=['实际射频频率','归一化频率'][j]
    fig.suptitle(('历史摆位' if old else '当前摆位')+'  /  '+title+'下的相位残差',fontsize=17,y=.98)
    for i,ax in enumerate(axes):
        style(ax)
        ax.axhline(0,color='#8495a4',lw=.85)
        for xc in ([0] if j else [2452,2462]):ax.axvline(xc,color='#788895',ls=':',lw=1)
        ax.set_title((['COM6   板载天线','COM9   外置天线'] if old else ['COM13   近端，距 S31 约 10 cm','COM9   遮挡端'])[i],loc='left',fontsize=11)
        for m,col,ls in zip(names,['#9750a1','#0073b4','#008c72','#e36517'],['--','-','-.','-']):
            y,med=curves[m]
            x=grids[m][j]
            for s in (grids[m][1]<0,grids[m][1]>0):
                if not old:ax.fill_between(x[s],med[:,i].min(0)[s],med[:,i].max(0)[s],color=col,alpha=.19)
                ax.plot(x[s],y[i+2*old,s],ls,color=col,lw=1.9,label=names[m] if s[0] else None)
        ax.set_ylabel('相位残差 (°)')
        ax.set_xlim((-1,1) if j else (2433,2472))
    if not j:axes[-1].set_xticks([2434,2440,2446,2452,2457,2462,2467,2472])
    axes[-1].set_xlabel('（子载波频率 − 中心频率） / 半带宽' if j else '子载波频率 (MHz)     |     HT40 中心 2452 MHz，其他模式中心 2462 MHz')
    fig.legend(*axes[0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.94),ncol=4,frameon=False)
    fig.text(.5,.018,'逐包去常数和线性斜率   /   曲线为同包样本的逐频点中位数   /   '+('历史数据单独统计' if old else '阴影为三轮中位数范围'),ha='center',fontsize=10)
    fig.subplots_adjust(top=.835,bottom=.15,hspace=.24,left=.09,right=.965)
    fig.savefig(p/(('old_' if old else '')+['actual','normalized'][j]+'.png'),dpi=150)
    plt.close(fig)
for j in range(2):
    for old in (False,True):plot(j,old)

# All four PHYs share these 52 RF bins. Fit only on them.
from functools import reduce
x=reduce(np.intersect1d,[g[0] for g in grids.values()])
X=np.c_[np.ones_like(x),x-x.mean()]
fig,axs=plt.subplots(2,1,figsize=(10,6),sharex=True,sharey=True)
for i,ax in enumerate(axs):
    style(ax)
    ax.set_title(['COM13   近端','COM9   遮挡端'][i],loc='left')
    ax.set_ylabel('相位残差 (°)')
    for m,col,ls in zip(names,['#9750a1','#0073b4','#008c72','#e36517'],['--','-','-.','-']):
        a=curves[m][0][i,np.searchsorted(grids[m][0],x)]
        z=a-X@np.linalg.lstsq(X,a,rcond=None)[0]
        for s in [x<2462,x>2462]:
            ax.plot(x[s],z[s],ls,color=col,lw=2,label=names[m] if s[0] else None)
    y=curves[2][0][i]
    print('HT40 central edges',y[56:58])
    ax.axhline(0,lw=.7,color='grey')
axs[1].set_xlabel('实际频率 (MHz)    /    仅取四种模式共有的 52 个频点，统一重拟合常数和斜率')
fig.suptitle('相同射频频点下的相位形状对比',fontsize=16)
fig.legend(*axs[0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.94),ncol=4,frameon=False)
fig.subplots_adjust(top=.81,hspace=.25,bottom=.14)
fig.savefig(p/'common.png',dpi=145)
