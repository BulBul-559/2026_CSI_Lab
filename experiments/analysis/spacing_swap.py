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
d,e=[analyze(x)[0] for x in 'DE']
p=e[[0,1,3,2,5,4]].copy()
p[:2]*=-1
import csv
with open('runs/spacing-DE.csv','w',newline='',encoding='utf-8-sig') as f:
    w=csv.writer(f)
    w.writerow(['D reference','same board RMS','assumed same position RMS'])
    for label,a,b in zip(['phase difference deg','amplitude difference dB','COM6 dB','COM9 dB','COM6 deg','COM9 deg'],rms(d-e),rms(d-p)):
        w.writerow([label,a,b])
        print(label,round(a,4),round(b,4))
fig,axes=plt.subplots(2,2,figsize=(12,7),constrained_layout=True)
names=['COM6 板载','COM9 外置']
for i,ax in enumerate(axes.flat):
    j=i%2
    ax.set_title('以 D 组 '+names[j]+' 为参考')
    for y,c,label,ls in [(d[i+2],'#172554','D '+names[j],'-'),(e[i+2],'#e15b23','E '+names[j],'-'),(p[i+2],'#069684','E '+names[1-j],'--')]:
        for m in (k<0,k>0):
            ax.plot(k[m],y[m],ls,color=c,lw=1.6,label=label if k[m][0]<0 else None)
    ax.set_ylabel('相对幅度 (dB)' if i<2 else '相位残差 (°)')
    if i>=2: ax.set_xlabel('子载波索引')
    style(ax)
    ax.legend(fontsize=9)
fig.suptitle('交换位置前后  |  242 个子载波的 30 秒中位数',fontsize=16)
fig.savefig('runs/spacing-DE.png',dpi=160)
