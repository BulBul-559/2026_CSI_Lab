from experiments.analysis.phase_plot import np,plt,style,Path
import json
k=np.r_[-122:-1,2:123]
def rms(x):
    return np.sqrt(np.mean(x*x,axis=-1))
def med(x):
    return np.median(x,axis=0)
def analyze(letter):
    root=Path('runs/spacing-'+letter)
    d=np.load(root/'paired.npz')
    q=d['qi']
    z=(q[...,1]+1j*q[...,0])[:,:,k+122]
    h=z[0]*z[1].conj()
    ph=np.angle(h*np.exp(-1j*np.angle(h.sum(1))[:,None]),deg=True)
    db=20*np.log10(np.maximum(abs(z),1))
    db-=np.median(db,axis=2,keepdims=True)
    th=np.unwrap(np.angle(z),axis=2)
    th-=th.mean(axis=2,keepdims=True)
    th=np.rad2deg(th-(th@k/(k@k))[...,None]*k)
    t=(d['tx_us']-d['tx_us'][0])/1e6
    vals=np.array([ph,db[0]-db[1],*db,*th])
    rss=d['rssi']
    keep=~((t>=10)&(t<15)) if letter=='B' else t>=0
    masks=[(t>=j)&(t<j+5) for j in range(0,30,5)]
    print(letter,'gap ms',np.diff(t).max()*1000,'zeros',np.sum(abs(z)==0),'unique',[len(np.unique(x,axis=0)) for x in q])
    print('RSSI',np.median(rss,axis=1),np.array([np.median(rss[:,idx],axis=1) for idx in masks]).T.tolist())
    for j,idx in enumerate(masks):
        stats.append([letter,j*5,int(idx.sum()),*np.median(rss[:,idx],axis=1)])
    windows=np.stack([np.median(vals[:,idx],axis=1) for idx in masks])
    print('within 5s median pair distance',np.round(np.median([rms(windows[i]-windows[j]) for i in range(6) for j in range(i)],axis=0),3))
    return np.median(vals,axis=1),np.median(vals[:,keep],axis=1),t,rss,windows
stats=[]
runs=list(map(analyze,'ABCD'))
names=['diff_deg','diff_db','fixed_db','external_db','fixed_deg','external_deg']
import csv
a,b,c,d=[x[0] for x in runs]
ab,bc,ac,ad,bd,cd=[rms(x-y) for x,y in [(a,b),(b,c),(a,c),(a,d),(b,d),(c,d)]]
assert np.allclose(np.loadtxt('runs/spacing-ABC.csv',delimiter=',',skiprows=1,usecols=(1,2,3)).T,[ab,bc,ac],atol=1e-6)
with open('runs/spacing-ABCD.csv','w',newline='') as f:
    w=csv.writer(f)
    w.writerow(['metric','AB','BC','AC','AD','BD','CD','AD_over_AB'])
    for row in zip(names,ab,bc,ac,ad,bd,cd,ad/ab):
        w.writerow(row)
        print(row[0],np.round(row[1:],4))
ds=np.array([rms(runs[-1][-1]-ref) for ref in (a,b,c)])
print('D blocks nearest A',np.sum(ds.argmin(axis=0)==0,axis=0))
with open('runs/spacing-ABCD-blocks.csv','w',newline='') as f:
    w=csv.writer(f)
    w.writerow(['group','start_s','pairs','fixed_dBm','external_dBm'])
    w.writerows(stats)
fig,axes=plt.subplots(2,2,figsize=(12,7),layout='constrained')
for ax,title in zip(axes.flat,['外置天线 RSSI · 每 0.5 秒中位数（dBm）','外置天线相对幅度（dB）','两路相位差 · 去公共旋转（°）','外置天线相位残差（°）']):
    style(ax)
    ax.set_title(title,loc='left')
for label,col,(prof,_,t,rss,windows) in zip(['A · 初始','B · 移动后','C · 原位复测','D · 近似回位'],['#1472ae','#db6126','#00866a','#862abb'],runs):
    axes[0,0].plot(np.arange(.25,30,.5),[np.median(rss[1,(t>=s)&(t<s+.5)]) for s in np.arange(0,30,.5)],color=col,label=label,lw=1.8)
    for ax,i in zip(list(axes.flat)[1:],[3,0,5]):
        y=np.full(245,np.nan);y[k+122]=prof[i]
        ax.plot(np.arange(-122,123),y,color=col,lw=1.7,ls='--' if label.startswith('D') else '-')
        ax.set_xticks([-122,-61,0,61,122]);ax.set_xlim(-122,122)
        ax.set_xlabel('子载波索引')
axes[0,0].set_xlabel('各组内时间（秒）')
axes[0,0].legend(frameon=False,ncol=2,fontsize=9)
fig.suptitle('外置天线位置与时间变化   /   2462 MHz  ·  每组 30 秒  ·  频域曲线取逐子载波中位数',fontsize=15)
fig.savefig('runs/spacing-ABCD.png',dpi=154)
