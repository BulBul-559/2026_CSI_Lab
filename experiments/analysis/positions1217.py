from experiments.analysis.phase_plot import np,plt,Path,style
import hashlib,csv,json
from itertools import combinations
p=Path('runs/positions1217')
f=p/'COM13.csv'
assert hashlib.sha256(f.read_bytes()).hexdigest()=='d406df8ae13139782da3faa60858bd04dcb4a34f4a5e76b8ac08202dae92939d'
k,x,t,re,im=np.loadtxt(f,delimiter=',',skiprows=1).T
assert np.array_equal(k,np.r_[np.arange(-122,-1),np.arange(2,123)])
fac=np.exp(-1j*np.deg2rad(t))
assert np.allclose(fac,re+1j*im)
chs=[1,6,11]
def rms(x):return np.sqrt(np.mean(x*x,axis=-1))
dirs={'old':Path('runs/ch1217')}
dirs.update({q.name:q for q in sorted(p.glob('P*')) if q.is_dir() and (q/'summary.json').exists() and len(json.loads((q/'summary.json').read_text()))==9})
curves={};errors=np.zeros(2)
with open(p/'stats.csv','w',newline='') as file:
    w=csv.writer(file)
    w.writerow('position,channel,paired,used,rssi13,rssi9,pre_rms,post_rms,max_repeat_phase,max_repeat_amp,amp_span_db'.split(','))
    for name,d in dirs.items():
        for c in chs:
            rows=[];rss=[];n=0
            for r in range(1,4):
                with np.load(d/f'r{r}-{c}.npz') as ds:
                    q=ds['qi']
                    h=(q[...,1]+1j*q[...,0])[...,(k+122).astype(int)]
                    n+=h.shape[1]
                    good=(h!=0).all(axis=(0,2))
                    h=h[:,good]
                    rss.append(ds['rssi'][:,good])
                    a=np.unwrap(np.angle(h),axis=-1)
                    a-=a.mean(-1,keepdims=True)+(a@k/(k@k))[...,None]*k
                    amp=20*np.log10(abs(h))
                    amp-=amp.mean(-1,keepdims=True)
                    b=h[1]*fac
                    errors[0]=max(errors[0],abs(20*np.log10(abs(b)/abs(h[1]))).max())
                    assert np.allclose(b/abs(b),np.exp(1j*(np.angle(h[1])-np.deg2rad(t))))
                    rows.append(np.stack([np.rad2deg(a[1]),np.rad2deg(a[1])-t,amp[1],np.rad2deg(a[0])-t]))
            y=np.median(np.concatenate(rows,axis=1),axis=1)
            curves[name,c]=y
            repeat=np.max([rms(u-v) for u,v in combinations([np.median(row,axis=1) for row in rows],2)],axis=0)
            stats=[c,n,sum(a.shape[1] for a in rows),*np.median(np.concatenate(rss,axis=1),axis=1),*rms(y[:2]),*repeat[1:3],np.ptp(y[2])]
            w.writerow([name,*stats])
            print(name,np.round(stats,2))
with open(p/'distances.csv','w',newline='') as file:
    w=csv.writer(file)
    w.writerow('base,other,channel,before_deg,after_deg,amp_db,control13_deg'.split(','))
    for i,j in combinations(dirs,2):
        for c in chs:
            diff=curves[i,c]-curves[j,c]
            errors[1]=max(errors[1],abs(diff[0]-diff[1]).max())
            w.writerow([i,j,c,*rms(diff)])
            if i=='P0' or j=='P0':print(i,j,c,np.round(rms(diff),2))
print('max errors dB,deg',errors)
assert max(errors)<1e-8
with open(p/'curves.csv','w',newline='') as file:
    w=csv.writer(file)
    w.writerow('position,channel,k,MHz,template_deg,before_deg,after_deg,relative_db,COM13_after_deg'.split(','))
    for (label,c),y in curves.items():
        for row in zip(k,2407+5*c+x*10,t,*y):w.writerow([label,c,*row])
labels={'old':'上轮原位','P0':'P0 原位复测','P1':'P1','P2':'P2','P3':'P3 回位'}
colors={'old':'#8594a7','P0':'#0953a0','P1':'#cb5609','P2':'#00836a','P3':'#8f4da5'}
fig,axs=plt.subplots(3,3,figsize=(14,9),sharex=True,sharey='row')
for j,c in enumerate(chs):
    for i,axis in enumerate(axs[:,j]):
        style(axis)
        axis.axhline(0,color='#778da0',lw=.75)
        if i==0:axis.set_title(f'CH {c}   ·   {2407+5*c} MHz',pad=10)
        if j==0:axis.set_ylabel(['补偿前 (°)','固定模板补偿后 (°)','相对幅度 (dB)'][i])
        if i==2:axis.set_xlabel('子载波索引')
        axis.set_xticks([-122,-61,0,61,122])
        axis.set_xlim(-123,123)
        for label in dirs:
            for s in [k<0,k>0]:
                axis.plot(k[s],curves[label,c][i,s],color=colors[label],ls='--' if label in ('old','P3') else '-',lw=1.6,label=labels[label] if s[0] else None)
fig.suptitle('COM9 天线位置对比   /   同一条 COM13 相位模板',fontsize=18,y=.985)
fig.legend(*axs[0,0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.95),ncol=5,frameon=False)
fig.subplots_adjust(top=.855,bottom=.12,left=.075,right=.975,hspace=.13,wspace=.065)
fig.text(.5,.02,'每条曲线取三轮有效报文的逐频点中位数   |   上两行纵轴范围不同   |   幅度逐包减去频带平均 dB，补偿前后重合',ha='center')
fig.savefig(p/'positions.png',dpi=155)
plt.close(fig)
fig,axs=plt.subplots(2,3,figsize=(13,6.4),sharex=True,sharey='row')
for j,c in enumerate(chs):
    for i,axis in enumerate(axs[:,j]):
        style(axis)
        axis.axhline(0,color='#7890a4',lw=.8)
        if not i:axis.set_title(f'CH {c}')
        if not j:axis.set_ylabel(['COM9 相对 P0 的变化 (°)','COM13 相对 P0 的变化 (°)'][i])
        for label in dirs:
            if label=='P0':continue
            y=curves[label,c]-curves['P0',c]
            for s in [k<0,k>0]:
                axis.plot(k[s],y[[1,3][i],s],color=colors[label],ls='--' if label in ('old','P3') else '-',lw=1.7,label=labels[label] if s[0] else None)
        axis.set_xticks([-122,-61,0,61,122])
        if i:axis.set_xlabel('子载波索引')
lim=max(abs(b) for ax in axs.flat for b in ax.get_ylim())
for ax in axs.flat:ax.set_ylim(-lim,lim)
fig.suptitle('相对 P0 的相位变化   /   移动接收端与固定接收端',fontsize=17)
fig.legend(*axs[0,0].get_legend_handles_labels(),loc='upper center',bbox_to_anchor=(.5,.93),ncol=5,frameon=False)
fig.subplots_adjust(top=.79,bottom=.15,left=.075,right=.975,hspace=.14,wspace=.08)
fig.text(.5,.025,'同一纵轴范围   |   灰色虚线表示上轮与本轮原位测量的差异   |   固定模板在位置作差时抵消',ha='center')
fig.savefig(p/'difference.png',dpi=150)
